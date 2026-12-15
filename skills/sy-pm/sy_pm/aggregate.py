"""Scripted round-trips over the read/write primitives: schedule, issue, bug-resolve. No guessing beyond documented queries."""
import argparse
import calendar
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from . import reads, transition, writes
from .common import BUG_CODE, ID, ISSUE_CODE as ISSUE, KEY, PMError
from .flow import SHANGHAI, _shift_month
from .reads import _MINE
from .forms import matches

COMMANDS = frozenset(("schedule", "issue", "bug-resolve", "bug-stats"))
LOOKUP_MAX_PAGES = 10
ACCOUNT = re.compile(r"[A-Za-z0-9._-]{1,128}")
BUG_COUNTS = {"total": "total_bug", "open": "open_bug", "confirmed": "sure_bug", "resolved": "resolve_bug", "closed": "close_bug"}


def _ambiguous(kind, candidates):
    raise PMError("AMBIGUOUS", "对应多个候选，请指定内部 key、数字 ID 或页面链接后重试", candidates=candidates, kind=kind)


def _not_found():
    raise PMError("NOT_FOUND", "没有匹配结果；请核对账号、业务编号或改用内部 key / 数字 ID / 页面链接")


def _window(args, today):
    if args.range:
        start, end = args.range
        if not (reads._day(start) and reads._day(end) and start <= end):
            raise PMError("INVALID_INPUT", "日期必须为有效的 YYYY-MM-DD，结束日不得早于开始日")
        return start, end
    if args.week:
        start = today - timedelta(days=today.weekday())
        end = start + timedelta(days=6)
    elif args.month:
        start = today.replace(day=1)
        end = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    else:
        return _shift_month(today, -1).isoformat(), _shift_month(today, 1).isoformat()
    return start.isoformat(), end.isoformat()


def resolve_user(api, text):
    if ACCOUNT.fullmatch(text):
        exact = reads.exact_users(api, [text])
        if len(exact) > 1:
            _ambiguous("user", exact)
        if exact:
            return exact[0]
    users = reads.run(api, argparse.Namespace(command="users", text=text))
    exact = [u for u in users if u["name"] == text]
    if len(exact) > 1:
        _ambiguous("user", exact)
    if len(exact) == 1:
        return exact[0]
    if len(users) > 1:
        _ambiguous("user", users)
    if not users:
        _not_found()
    return users[0]


def schedule(api, *, user, start, end, page=1, page_size=20, include_paused=False, include_exempt=False, json_=False):
    who = resolve_user(api, user)
    raw = reads.gantt(api, user=who["name"], start=start, end=end, page=page, page_size=page_size,
                      include_paused=include_paused, include_exempt=include_exempt)
    if json_:
        return dict(raw, ok=True, user=who["name"], display_name=who["display_name"], start=start, end=end)
    tasks = []
    for person in raw["rows"]:
        for demand in person.get("children", []):
            for task in demand.get("children", []):
                for day, workload in sorted(task["days"].items()):
                    if workload == "":
                        continue  # 甘特每行带窗口内全部日期列，任务区间外为空串（GanttController.php:441, 515-518）。
                    tasks.append({"date": day, "issue_code": demand["issue_code"], "name": task["name"], "workload": workload})
    tasks.sort(key=lambda t: (t["date"], t["issue_code"], t["name"]))
    return {"ok": True, "user": who["name"], "display_name": who["display_name"], "start": start, "end": end,
            "tasks": tasks, "pagination": raw["pagination"]}


def classify(ref):
    """Return (kind, reference) for a PM key, numeric ID, business code or page URL; raise INVALID_INPUT otherwise."""
    if not isinstance(ref, str) or not ref.strip() or ref != ref.strip():
        raise PMError("INVALID_INPUT", "--ref 不能为空或含首尾空白")
    if matches(KEY, ref):
        return "auto", ref
    if matches(ID, ref):
        return "auto", ref
    if ISSUE.fullmatch(ref):
        return "requirement", ref
    if BUG_CODE.fullmatch(ref):
        return "bug-code", ref
    if ref.startswith(("http://", "https://")):
        parts = urlsplit(ref)
        ident = (parse_qs(parts.query).get("issue_id") or [""])[0]
        if not (matches(KEY, ident) or matches(ID, ident)) or parts.hostname is None:
            raise PMError("INVALID_INPUT", "页面链接须为含 issue_id 参数的 PM 详情地址")
        return ("bug" if "/pages/bug/" in parts.path else "requirement"), ident
    raise PMError("INVALID_INPUT", "无法识别的引用；须为 PM-数字、数字 ID、SY-P/B/T 编号或页面链接")


def _month_windows(today, months):
    """First and last day of each of the most recent calendar months, most recent first, as ISO date strings."""
    windows = []
    for step in range(0, months):
        first = _shift_month(today.replace(day=1), -step)
        last = _shift_month(first, 1).replace(day=1) - timedelta(days=1)
        windows.append((first.isoformat(), last.isoformat()))
    return windows


def _scheduled_keys(api, code):
    """Read one calendar month at a time, reusing a demand's code across pages and months."""
    records = {}
    for start, end in _month_windows(datetime.now(SHANGHAI).date(), 12):
        for person in _lookup_rows(lambda page: reads.gantt(api, user=_MINE, start=start, end=end, page=page,
                                                           page_size=100, records=records)):
            for demand in person["children"]:
                if demand["issue_code"] == code:
                    yield demand["issue_key"]


def _lookup_rows(fetch):
    expected = None
    seen = 0
    for page in range(1, LOOKUP_MAX_PAGES + 1):
        data = fetch(page)
        size, total = (data["pagination"][field] for field in ("per_page", "total"))
        if expected is None:
            expected = size, total
        if (size, total) != expected or len(data["rows"]) != min(size, total - seen):
            raise PMError("INVALID_RESPONSE", "PM 编号查询的分页不完整或在读取期间变化；请用内部 key、数字 ID 或页面链接")
        yield from data["rows"]
        seen += len(data["rows"])
        if seen == total:
            return
    raise PMError("LIMIT_EXCEEDED", "PM 编号查询超过分页上限；请用内部 key、数字 ID 或页面链接")


def _issuetype(row):
    value = row.get("issuetype")
    if isinstance(value, dict):
        return reads._text(value, "name") or reads._text(value, "value")
    return value if isinstance(value, str) else ""


def _view_keys(api, code):
    """第三路来源：PM「全部需求」视图按编号搜索，只认业务编号逐字相等且不是 Bug 的行。"""
    for page in range(1, LOOKUP_MAX_PAGES + 1):
        rows, pager = reads.search_requirements(api, code, page=page)
        for row in rows:
            if not isinstance(row, dict) or _issuetype(row) == "Bug":
                continue
            key = reads._text(row, "key")
            if KEY.fullmatch(key) and reads._text(row, "customfield_12463").strip() == code:
                yield key
        if page * pager["per_page"] >= pager["total"]:
            return


def resolve_requirement_code(api, code):
    """Resolve SY-P/SY-B/SY-T to the internal PM key.

    Three independent sources carry the pairing: the signed-in account's schedule (every requirement node
    has issue_key and issue_code, whether or not it has bugs), the bug list filtered by requirement, and
    the PM「全部需求」view searched by the same code, which covers requirements that are neither scheduled
    for the caller nor linked to a bug. All are read; disagreement or multiple keys is reported as
    ambiguous, never chosen for the user.
    """
    keys = dict.fromkeys(_scheduled_keys(api, code))
    for row in _lookup_rows(lambda page: reads.bugs(api, issue=code, page=page)):
        if KEY.fullmatch(row["issue_key"]):
            keys[row["issue_key"]] = None
    keys.update(dict.fromkeys(_view_keys(api, code)))
    if not keys:
        raise PMError("NOT_FOUND", "没有匹配结果；本人排期、该需求的 Bug 列表与「全部需求」视图都未找到此编号。请用 PM-数字、数字 ID 或页面链接")
    if len(keys) > 1:
        _ambiguous("requirement", list(keys))
    return next(iter(keys))


def issue(api, ref, *, full=False):
    kind, ident = classify(ref)
    if kind == "bug-code":
        raise PMError("UNSUPPORTED", "SY-Bug 编号没有已证实的查询路径；请用 PM-数字、数字 ID 或页面链接")
    business_code = ident if kind == "requirement" and ISSUE.fullmatch(ident) else None
    if business_code:
        ident = resolve_requirement_code(api, business_code)
    if kind == "auto":
        record = reads._record(api, ident)
        issue_type = record.get("issuetype") if isinstance(record, dict) else None
        kind = "bug" if isinstance(issue_type, dict) and (issue_type.get("name") or issue_type.get("value")) == "Bug" else "requirement"
        detail = reads.detail_of(record, kind, api.origin)
    else:
        detail = reads.detail(api, kind, ident)
    if business_code and detail["issue_code"] != business_code:
        raise PMError("INVALID_RESPONSE", "需求详情的业务编号与请求不符；请核对内部 key 或页面链接")
    if full:
        return dict(detail, ok=True, kind=kind)
    picked = {k: detail[k] for k in ("key", "id", "summary", "type", "status", "priority", "url", "created", "updated") if k in detail}
    picked.update(ok=True, kind=kind)
    if kind == "requirement":
        picked.update(code=detail["issue_code"], dates=detail["dates"])
        if detail.get("prd_url"):
            picked["prd_url"] = detail["prd_url"]
    else:
        picked.update(code=detail["bug_code"], issue_code=detail["issue_code"], assignees=detail["assignees"])
        picked["dates"] = {k: detail[k] for k in ("confirmed_at", "resolved_at", "closed_at") if k in detail}
    return picked


def _count(value):
    if type(value) is int or (isinstance(value, str) and value.isascii() and value.isdigit()):
        return int(value)
    raise PMError("INVALID_RESPONSE", "PM 缺陷统计不是非负整数")


def bug_stats(api, ref):
    kind, ident = classify(ref)
    if kind not in ("auto", "requirement"):
        raise PMError("INVALID_INPUT", "--issue 须为需求的 SY-P/B/T 编号、内部 key、数字 ID 或页面链接")
    if ISSUE.fullmatch(ident):
        ident = resolve_requirement_code(api, ident)
    detail = reads.detail_of(reads._record(api, ident), "requirement", api.origin)
    data = api.post("/api/common/get-bug-info", {"issue_id": int(detail["id"])})
    if not isinstance(data, dict):
        raise PMError("INVALID_RESPONSE", "PM 缺陷统计结构不符")
    counts = {name: _count(data.get(field)) for name, field in BUG_COUNTS.items()}
    other = counts["total"] - sum(v for k, v in counts.items() if k != "total")
    if other < 0:
        raise PMError("INVALID_RESPONSE", "PM 缺陷分状态统计超过总数")
    if counts["total"] == 0 and reads.bugs(api, issue=detail["key"], page_size=1)["pagination"]["total"]:
        # 统计 SQL 异常时服务端返回全零（CommonController.php:334-335）；用缺陷列表核对后才认零。
        raise PMError("INVALID_RESPONSE", "缺陷统计为零但缺陷列表非空；改用 bugs --issue 分页核对")
    return {"ok": True, "issue_key": detail["key"], "issue_id": detail["id"], "issue_code": detail["issue_code"],
            "url": detail["url"], **counts, "other": other}


def resolve_bug_ref(api, ref):
    kind, ident = classify(ref)
    if kind not in ("auto", "bug"):
        raise PMError("INVALID_INPUT", "--bug 须为 PM-数字、数字 ID 或 Bug 页面链接；SY-Bug 编号没有已证实的查询路径")
    return ident


def register(subparsers):
    cmd = subparsers.add_parser("schedule", help="姓名→账号→排期→精简摘要，一条命令完成", allow_abbrev=False)
    cmd.add_argument("--user", required=True, help="PM 账号或姓名；姓名多个候选时退出 3")
    when = cmd.add_mutually_exclusive_group()
    when.add_argument("--week", action="store_true", help="本周（周一至周日，上海日期）")
    when.add_argument("--month", action="store_true", help="本月（1 日至月末，上海日期）")
    when.add_argument("--range", nargs=2, metavar=("START", "END"), help="自定义起止日 YYYY-MM-DD")
    cmd.add_argument("--page", type=int, default=1)
    cmd.add_argument("--page-size", type=int, default=20)
    cmd.add_argument("--json", dest="as_json", action="store_true", help="输出原始 user-gantt 结构")
    ref = subparsers.add_parser("issue", help="按业务编号、内部 key、数字 ID 或页面链接读详情", allow_abbrev=False)
    ref.add_argument("--ref", required=True)
    ref.add_argument("--full", action="store_true", help="输出完整详情字段")
    stats = subparsers.add_parser("bug-stats", help="按需求统计缺陷总数与各状态数，不翻页", allow_abbrev=False)
    stats.add_argument("--issue", required=True, help="需求 SY-P/B/T 编号、内部 key、数字 ID 或页面链接")
    br = subparsers.add_parser("bug-resolve", help="读动作→判断是否先确认→预览/执行解决，输出同 bug-status", allow_abbrev=False)
    br.add_argument("--bug", required=True, help="PM-数字、数字 ID 或 Bug 页面链接")
    br.add_argument("--fields-file", help="解决动作的字段 JSON；预览时只校验线格式")
    br.add_argument("--execute", action="store_true")
    br.add_argument("--idempotency-key")


def run(api, args):
    if args.command == "bug-resolve" and getattr(args, "idempotency_key", None) is not None and not getattr(args, "execute", False):
        raise PMError("INVALID_INPUT", "--execute 和有效的 --idempotency-key 必须同时提供")
    if args.command == "schedule":
        reads._page_inputs(args.page, args.page_size)
        start, end = _window(args, datetime.now(SHANGHAI).date())
        return schedule(api, user=args.user, start=start, end=end, page=args.page, page_size=args.page_size, json_=args.as_json)
    if args.command == "issue":
        return issue(api, args.ref, full=args.full)
    if args.command == "bug-stats":
        return bug_stats(api, args.issue)
    if args.command == "bug-resolve":
        progress = {"steps": []}
        try:
            ref = resolve_bug_ref(api, args.bug)
            return transition.status(api, argparse.Namespace(**{**vars(args), "bug": ref, "action": "resolve"}), progress)
        except (PMError, OSError, KeyboardInterrupt) as exc:
            raise writes.failure(exc, progress) from None
    raise PMError("INVALID_INPUT", "未知的聚合命令")


