"""SQLQuery (Archery) wire contract on top of the sy-sso application session."""
import json
import re
from decimal import Decimal
from io import StringIO
from urllib.parse import urlencode

from .common import MESSAGES, SQError
from .resources import visible_mysql_instance

SYSTEM = "sqlquery"
MAX_QUERY_BODY, MAX_RESOURCE_BODY, MAX_LIST_BODY = 8 << 20, 2 << 20, 2 << 20
METRIC = re.compile(r"\A[0-9]{1,64}(?:\.[0-9]{1,64})?\Z")
JSON_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
REQUIRED_COOKIES = ("sessionid", "csrftoken")
CONTROL = ("\x00", "\r", "\n")
TRUSTED_ORIGIN = "https://sqlquery.sy.soyoung.com"
LOOPBACK_ORIGIN = re.compile(r"\Ahttp://127\.0\.0\.1:[1-9][0-9]{0,4}\Z")


def _sso_home():
    import os
    import sys
    from pathlib import Path
    if os.environ.get("SY_SSO_HOME"):
        home = Path(os.environ["SY_SSO_HOME"])
    else:
        home = Path(__file__).resolve().parents[2] / "sy-sso"
    if not (home / "sy_sso" / "bridge.py").is_file():
        raise SQError("DEPENDENCY_MISSING", MESSAGES["DEPENDENCY_MISSING"])
    if str(home) not in sys.path:
        sys.path.insert(0, str(home))


def bridge():
    # sy_sso.bridge 是基础设施唯一来源：先定位 sy-sso 目录，再导入其 bridge 模块
    _sso_home()
    try:
        from sy_sso import bridge as module
    except Exception:
        raise SQError("DEPENDENCY_MISSING", MESSAGES["DEPENDENCY_MISSING"]) from None
    return module


PACKAGE_EXIT_CODES = {"SQL_REJECTED": 2, "DATABASE_MISMATCH": 2}
CONTRACT_EXIT_CODES = {"AUTH_REQUIRED": 2, "INVALID_INPUT": 2, "CONFIG_ERROR": 2, "DEPENDENCY_MISSING": 2,
                       "AUTH_TIMEOUT": 3, "UNSUPPORTED": 4, "CANCELED": 130}


def exit_codes():
    # 以 bridge 为准；bridge 自身不可用时退回 CONTRACT §2 的冻结退出码，保证 DEPENDENCY_MISSING 仍退出 2
    try:
        base = bridge().EXIT_CODES
    except SQError:
        base = CONTRACT_EXIT_CODES
    return {**base, **PACKAGE_EXIT_CODES}


def mapper():
    return bridge().FailureMapper(SQError, MESSAGES)


def load_sso():
    mapped = bridge().FailureMapper(SQError, MESSAGES)
    try:
        return mapped(bridge().load_sso)
    except SQError as exc:
        if exc.code == "DEPENDENCY_MISSING":
            raise SQError("DEPENDENCY_MISSING", MESSAGES["DEPENDENCY_MISSING"]) from None
        raise


def open_session():
    sso = load_sso()
    try:
        return Client(bridge().FailureMapper(SQError, MESSAGES)(sso.auth.app_session, SYSTEM))
    except SQError:
        raise
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        raise SQError("LOCAL_ERROR", "无法建立 SQLQuery 会话；检查 sy-sso 与本地目录") from None


def _guard(call, *args, **kwargs):
    try:
        return bridge().FailureMapper(SQError, MESSAGES)(call, *args, **kwargs)
    except SQError:
        raise
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        raise SQError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"]) from None


def _no_pairs(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def _loads(raw):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_no_pairs, parse_float=RawNumber, parse_constant=RawNumber)
    except (ValueError, UnicodeError, RecursionError):
        raise SQError("INVALID_RESPONSE", "SQLQuery 响应不是有效 JSON") from None


def plain(value):
    """Decode-tree to output-tree: Decimal floats become exact number literals, nothing passes through float."""
    if isinstance(value, Decimal):
        return RawNumber(str(value))
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


class RawNumber:
    """A number kept as its original literal text so no float conversion loses precision."""
    __slots__ = ("text",)

    def __init__(self, text):
        if not JSON_NUMBER.fullmatch(text):
            raise ValueError("invalid JSON number")
        self.text = text


def encode_json(value):
    """Write exact numeric literals alongside JSON-escaped strings in one pass."""
    buffer = StringIO()
    scalar = json.JSONEncoder(ensure_ascii=False, allow_nan=False).encode

    def write(item):
        if isinstance(item, RawNumber):
            buffer.write(item.text)
        elif isinstance(item, dict):
            buffer.write("{")
            for index, (key, child) in enumerate(item.items()):
                if index:
                    buffer.write(",")
                buffer.write(scalar(key) + ":")
                write(child)
            buffer.write("}")
        elif isinstance(item, (list, tuple)):
            buffer.write("[")
            for index, child in enumerate(item):
                if index:
                    buffer.write(",")
                write(child)
            buffer.write("]")
        else:
            buffer.write(scalar(item))

    try:
        write(value)
        return buffer.getvalue().encode("utf-8")
    except (RecursionError, TypeError, ValueError):
        raise SQError("INVALID_RESPONSE", "SQLQuery 响应无法编码为 JSON") from None


def emit(result, api=None):
    """Redact decoded strings and keys before encoding the exact numeric literals."""
    secrets = api.cookie_values() if api is not None and hasattr(api, "cookie_values") else ()
    return encode_json(bridge().redact(result, secrets) if secrets else result)


def envelope(raw):
    data = _loads(raw)
    if not isinstance(data, dict) or type(data.get("status")) is not int:
        raise SQError("INVALID_RESPONSE", "SQLQuery 响应缺少业务状态")
    if data["status"] in (401, 403):
        raise SQError("AUTH_REQUIRED", MESSAGES["AUTH_REQUIRED"])
    if data["status"] != 0:
        raise SQError("SQLQUERY_REJECTED", "SQLQuery 平台拒绝了本次请求；不回显平台消息")
    if "data" not in data or data["data"] is None:
        raise SQError("INVALID_RESPONSE", "SQLQuery 成功响应缺少 data；不能当成空结果")
    return data["data"]


def _metric(value):
    # 参考用 ParseFloat 校验：整数字面量（如 seconds_behind_master: 0）同样合法
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise SQError("INVALID_RESPONSE", "SQLQuery 耗时或主从延迟字段无效")
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, RawNumber):
        text = value.text
    elif isinstance(value, str):
        text = value
    else:
        text = None
    if text is None or not METRIC.fullmatch(text):
        raise SQError("INVALID_RESPONSE", "SQLQuery 耗时或主从延迟字段无效")
    whole, dot, fraction = text.partition(".")
    return RawNumber((whole.lstrip("0") or "0") + dot + fraction)


def _name(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and value == value.strip() and not any(c in value for c in CONTROL)


class Client:
    def __init__(self, session):
        self.session = session
        origin = getattr(session, "origin", None)
        if origin != TRUSTED_ORIGIN and not (isinstance(origin, str) and LOOPBACK_ORIGIN.fullmatch(origin)):
            raise SQError("CONFIG_ERROR", "SQLQuery 应用会话来源不受信任")
        self.origin = origin

    def cookie_values(self):
        return self.session.cookie_values()

    def _ready(self):
        if not self.session.has_cookies(*REQUIRED_COOKIES):
            raise SQError("AUTH_REQUIRED", "SQLQuery 会话缺少查询页 Cookie；运行 sy-sso login --system sqlquery")

    def _get(self, path, params, limit):
        self._ready()
        raw = _guard(self.session.get, path, params=params)
        if not isinstance(raw, (bytes, bytearray)) or not raw or len(raw) > limit:
            raise SQError("INVALID_RESPONSE", "SQLQuery 响应为空或超过大小上限")
        return envelope(bytes(raw))

    def _csrf(self):
        rows = {row["name"]: row["value"] for row in self.session.cookies() if row["name"] == "csrftoken" and row["value"]}
        if not rows:
            raise SQError("AUTH_REQUIRED", "SQLQuery 会话缺少查询页 CSRF Cookie；运行 sy-sso login --system sqlquery")
        return rows["csrftoken"]

    def instances(self):
        data = self._get("/group/user_all_instances/", {"tag_codes[]": "can_read"}, MAX_LIST_BODY)
        if not isinstance(data, list):
            raise SQError("INVALID_RESPONSE", "SQLQuery 实例列表无效")
        rows = []
        for record in data:
            name, kind = (record.get("instance_name"), record.get("db_type")) if isinstance(record, dict) else (None, None)
            if not _name(name) or not _name(kind):
                raise SQError("INVALID_RESPONSE", "SQLQuery 实例缺少名称或引擎")
            if kind == "mysql":
                rows.append({"name": name, "db_type": kind})
        return rows

    def resources(self, instance, database=None):
        params = {"instance_name": instance, "resource_type": "database"}
        if database is not None:
            params.update(resource_type="table", db_name=database, schema_name="")
        data = self._get("/instance/instance_resource/", params, MAX_RESOURCE_BODY)
        if not isinstance(data, list) or not all(_name(n) for n in data):
            raise SQError("INVALID_RESPONSE", "SQLQuery 资源列表无效")
        return data

    def require_instance(self, name):
        visible_mysql_instance(self.instances(), name)
        self._ready()

    def query(self, instance, database, sql, limit):
        self.require_instance(instance)
        form = urlencode({"instance_name": instance, "db_name": database, "schema_name": "", "tb_name": "", "sql_content": sql, "limit_num": str(limit)})
        raw = _guard(self.session.request, "POST", "/query/", body=form.encode("utf-8"),
                     content_type="application/x-www-form-urlencoded",
                     headers={"X-CSRFToken": self._csrf(), "X-Requested-With": "XMLHttpRequest"})
        if not isinstance(raw, (bytes, bytearray)) or not raw or len(raw) > MAX_QUERY_BODY:
            raise SQError("INVALID_RESPONSE", "SQLQuery 响应为空或超过大小上限")
        return normalize_result(envelope(bytes(raw)), limit)


def normalize_result(data, limit):
    if (not isinstance(data, dict) or not isinstance(data.get("column_list"), list) or not data["column_list"]
            or not isinstance(data.get("rows"), list)):
        raise SQError("INVALID_RESPONSE", "SQLQuery 表格结果无效")
    columns, rows = data["column_list"], data["rows"]
    if not all(isinstance(c, str) for c in columns) or len(rows) > limit or not all(isinstance(r, list) and len(r) == len(columns) for r in rows):
        raise SQError("INVALID_RESPONSE", "SQLQuery 列名无效或行列数不一致")
    result = {"columns": columns, "rows": rows, "row_count": len(rows)}
    for key in ("query_time", "mask_time", "seconds_behind_master"):
        if key in data:
            value = _metric(data[key])
            if value is not None:
                result[key] = value
    return result
