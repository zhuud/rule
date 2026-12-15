"""task-flow reads a bounded PM view, not a server change feed."""

import calendar
import hashlib
import re
from datetime import date, datetime, time, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from . import reads
from .reads import MAX_GANTT_DAYS
from .common import KEY, MAX_OUTPUT, PMError, encode

UTC = timezone.utc
SHANGHAI = ZoneInfo("Asia/Shanghai")
GANTT_PAGE_SIZE = 20
BUG_PAGE_SIZE = 50
MAX_PAGES = 20
MAX_DETAILS = 500
MAX_WINDOW_DAYS = 365
DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
STAMP = DATE + r"[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:[.][0-9]{1,6})?)?"
OFFSET = r"(?:Z|[+-][0-9]{2}:?[0-5][0-9])"
SCOPE = ("只扫描 PM 当前可见的本人排期及本人处理的 Bug；排期按指定日历或上海今天前后各一自然月。"
         "它按详情 updated 筛选，不是服务端变化流；若只改排期或归属而详情未更新，增量可能漏掉新入范围项。"
         "不跟踪日历外、不可见或已删除项，消失不等于删除；宿主须定期省略 --since 全量对账。")


def register(subparsers):
    pull = subparsers.add_parser("pull", help="拉取 task-flow 工作项", description=SCOPE, allow_abbrev=False)
    pull.add_argument("--assignee", choices=("me",), required=True)
    pull.add_argument("--since", help="带偏移的 ISO 时间；含边界，首次或全量对账可省略")
    pull.add_argument("--start", help="排期起日 YYYY-MM-DD，与 --end 成对传入")
    pull.add_argument("--end", help="排期止日 YYYY-MM-DD，含两端最多 365 天；超过 92 天报 LIMIT_EXCEEDED 供宿主拆分")
    pull.add_argument("--with-description", action="store_true", help="带 description_html 全文；默认截断到 2 KB")
    wb = subparsers.add_parser("writeback", help="task-flow 事件不等于 PM 状态流转", allow_abbrev=False)
    wb.add_argument("--id", required=True)
    wb.add_argument("--event", required=True, choices=("done", "blocked", "comment"))
    wb.add_argument("--body-file", required=True)
    wb.add_argument("--idempotency-key", required=True)


def _now():
    return datetime.now(UTC)


def _invalid():
    return PMError("INVALID_RESPONSE", "PM 返回的字段、身份或分页不一致；未推进游标")


def _limit():
    return PMError("LIMIT_EXCEEDED", "超过单次 PM 扫描上限；未推进游标")


def _shift_month(day, step):
    year, month = divmod(day.year * 12 + day.month - 1 + step, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def _window(start, end, sample):
    if start is None and end is None:
        today = sample.astimezone(SHANGHAI).date()
        return _shift_month(today, -1).isoformat(), _shift_month(today, 1).isoformat()
    try:
        if not all(isinstance(d, str) and re.fullmatch(DATE, d) for d in (start, end)):
            raise ValueError
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if not 0 <= (last - first).days < MAX_WINDOW_DAYS:
            raise ValueError
    except ValueError:
        raise PMError("INVALID_INPUT", "排期起止日须成对提供，含两端 1 至 365 天") from None
    if (last - first).days >= MAX_GANTT_DAYS:
        # PM 甘特单次最多 92 天（pm-server GanttController.php:242-245）；宿主按 LIMIT_EXCEEDED 拆分窗口。
        raise PMError("LIMIT_EXCEEDED", "PM 排期接口单次最多 92 天；请拆分窗口")
    return start, end


def _parse_stamp(value):
    value = re.sub(r"([+-][0-9]{2})([0-9]{2})$", r"\1:\2", value.replace("Z", "+00:00"))
    value = re.sub(r"\.([0-9]{1,6})", lambda m: "." + m[1].ljust(6, "0"), value)
    return datetime.fromisoformat(value)


def _since(value, sample):
    if value is None:
        return None
    try:
        if not isinstance(value, str) or not re.fullmatch(STAMP + OFFSET, value):
            raise ValueError
        stamp = _parse_stamp(value).astimezone(UTC)
        if stamp > sample:
            raise ValueError
        return stamp.replace(microsecond=0)  # PM 通常只精确到秒，重扫游标所在秒。
    except (OverflowError, ValueError):
        raise PMError("INVALID_INPUT", "since 须为不晚于采样开始的带偏移 ISO 时间") from None


def _in_interval(value, since, sample):
    if value in (None, "", "-"):
        return True
    try:
        if isinstance(value, str) and re.fullmatch(DATE, value):
            day = date.fromisoformat(value)
            first = datetime.combine(day, time.min, SHANGHAI)
            last = datetime.combine(day, time.max, SHANGHAI)
        elif isinstance(value, str) and re.fullmatch(STAMP + OFFSET + "?", value):
            stamp = _parse_stamp(value)
            first = last = stamp if stamp.tzinfo else stamp.replace(tzinfo=SHANGHAI)
        else:
            raise ValueError
        return first <= sample and (since is None or last >= since)
    except (OverflowError, ValueError):
        raise _invalid() from None


def _text(obj, name, *, required=False):
    value = obj.get(name)
    if value is None:
        value = ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise _invalid()
    return value


TASK_NUMBER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def _code(obj, name):
    """业务编号；PM 的已知占位符 "-" 表示缺失，其他非法值仍拒绝。"""
    value = _text(obj, name).strip()
    if value == "-":
        return ""
    if value and not TASK_NUMBER.fullmatch(value):
        raise _invalid()
    return value


def _url(obj, name, *, source=False):
    value = _text(obj, name, required=source)
    if value:
        try:
            parts = urlsplit(value)
            allowed = ("https",) if source else ("https", "http")
            if (parts.scheme not in allowed or not parts.hostname
                    or parts.username is not None or parts.password is not None
                    or any(c.isspace() or ord(c) < 32 for c in value)):
                raise ValueError
        except ValueError:
            raise _invalid() from None
    return value


def _person(value):
    if value is None:
        return ""
    if not isinstance(value, dict):
        raise _invalid()
    return _text(value, "name") or _text(value, "display_name")


def _pages(fetch, size, identity):
    total = None
    seen = set()
    for number in range(1, MAX_PAGES + 1):
        data = fetch(number, size)
        if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
            raise _invalid()
        rows, page = data["rows"], data.get("pagination")
        if not isinstance(page, dict) or any(type(page.get(k)) is not int for k in ("current_page", "per_page", "total")):
            raise _invalid()
        if total is None:
            total = page["total"]
        if page["current_page"] != number or page["per_page"] != size or page["total"] != total or total < 0:
            raise _invalid()
        if total > size * MAX_PAGES:
            raise _limit()
        offset = (number - 1) * size
        if len(rows) != min(size, total - offset):
            raise _invalid()
        for row in rows:
            if not isinstance(row, dict):
                raise _invalid()
            key = identity(row)
            if key in seen:
                raise _invalid()
            seen.add(key)
            yield row
        if offset + len(rows) == total:
            return
    raise _limit()


def _bug_ref(row):
    key = _text(row, "key")
    if key:
        if not KEY.fullmatch(key):
            raise _invalid()
        return key
    ref = str(row.get("id", ""))
    if not re.fullmatch(r"[1-9][0-9]*", ref):
        raise _invalid()
    return ref


def _collect(api, user, start, end, records):
    refs = {}

    def add(kind, ref, code):
        previous = refs.setdefault(ref, (kind, code))
        if previous != (kind, code):
            raise _invalid()
        if len(refs) > MAX_DETAILS:
            raise _limit()

    def gantt(page, size):
        return reads.gantt(api, user=user, start=start, end=end, page=page, page_size=size, records=records)

    for person in _pages(gantt, GANTT_PAGE_SIZE, lambda row: _text(row, "key", required=True)):
        if type(person.get("type")) is not int or person["type"] != 1:
            raise _invalid()
        if person["key"] != user:
            continue
        demands = person.get("children", [])
        if not isinstance(demands, list):
            raise _invalid()
        for demand in demands:
            if not isinstance(demand, dict) or type(demand.get("type")) is not int or demand["type"] != 2:
                raise _invalid()
            ref = _text(demand, "issue_key", required=True)
            if not KEY.fullmatch(ref):
                raise _invalid()
            add("requirement", ref, _code(demand, "issue_code"))

    def bugs(page, size):
        return reads.bugs(api, user=user, page=page, page_size=size)

    for row in _pages(bugs, BUG_PAGE_SIZE, _bug_ref):
        add("bug", _bug_ref(row), _code(row, "bug_code"))
    return refs


DESCRIPTION_LIMIT = 2048


def _description(html, full):
    if full or len(html) <= DESCRIPTION_LIMIT:
        return html
    return html[:DESCRIPTION_LIMIT] + "…[已截断，--with-description 取全文]"


def _item(kind, ref, code, detail, user, since, sample, cursor, full=False):
    if not isinstance(detail, dict):
        raise _invalid()
    key = _text(detail, "key", required=True)
    code_field = "issue_code" if kind == "requirement" else "bug_code"
    actual_ref = key if ref.startswith("PM-") else str(detail.get("id"))
    if not KEY.fullmatch(key) or actual_ref != ref or _code(detail, code_field) != code:
        raise _invalid()
    raw_type = _text(detail, "type", required=True)
    if (raw_type.casefold() == "bug") != (kind == "bug"):
        raise _invalid()
    if kind == "bug":
        owners = detail.get("assignees")
        if not isinstance(owners, list) or not all(isinstance(x, dict) for x in owners):
            raise _invalid()
        if user not in [_text(x, "name") for x in owners]:
            return key, None
    if not _in_interval(detail.get("updated"), since, sample):
        return key, None
    dates = detail.get("dates", {}) if kind == "requirement" else {}
    if not isinstance(dates, dict):
        raise _invalid()
    links = [_url(detail, k) for k in ("prd_url", "architecture_url")] if kind == "requirement" else []
    item = {
        "type": kind, "title": _text(detail, "summary", required=True), "description": _description(_text(detail, "description_html"), full),
        "source": {"kind": "pm", "mode": "script", "externalId": key,
                   "url": _url(detail, "url", source=True), "rawType": raw_type},
        "meta": {"assignee": user, "reporter": _person(detail.get("reporter")), "priority": _text(detail, "priority"),
                 "plannedStartAt": _text(dates, "planned_start"), "dueAt": _text(dates, "deadline"),
                 "estimate": "", "apps": [], "links": sorted(set(filter(None, links))),
                 "requirementRef": (_text(detail, "issue_key") or _text(detail, "issue_code")) if kind == "bug" else ""},
    }
    if code:
        item["meta"]["taskNumber"] = code
    item["source"]["contentHash"] = "sha256:" + hashlib.sha256(encode(item)).hexdigest()
    item["source"]["syncedAt"] = cursor
    return key, item


def run(api, args):
    if args.command == "writeback":
        raise PMError("UNSUPPORTED_EVENT", "未证实 PM 支持该 task-flow 事件；未读取正文、未写入或推进游标")
    if args.command != "pull" or getattr(args, "assignee", None) != "me":
        raise PMError("INVALID_INPUT", "pull 只接受 --assignee me")
    sample = _now()
    since = _since(getattr(args, "since", None), sample)
    start, end = _window(getattr(args, "start", None), getattr(args, "end", None), sample)
    user = api.user
    if not isinstance(user, str) or not re.fullmatch(r"[^\s,\x00-\x1f\x7f]+", user):
        raise _invalid()
    records = {}  # 排期补编号时已读的需求详情，下文复用，不重复请求。
    refs = _collect(api, user, start, end, records)
    cursor = sample.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    result = {"items": [], "nextCursor": cursor}
    size = len(encode(result)) + 1
    seen = set()
    for ref, (kind, code) in sorted(refs.items()):
        detail = reads.detail(api, kind, ref, records)
        key, item = _item(kind, ref, code, detail, user, since, sample, cursor, getattr(args, "with_description", False))
        if key in seen:
            raise _invalid()
        seen.add(key)
        if item is not None:
            size += len(encode(item)) + bool(result["items"])
            if size > MAX_OUTPUT:
                raise PMError("OUTPUT_LIMIT", "结果超过 1 MiB；未推进游标")
            result["items"].append(item)
    result["items"].sort(key=lambda item: item["source"]["externalId"])
    return result
