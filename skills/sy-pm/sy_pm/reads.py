"""Read PM business views; only project the fields belonging to each view."""
import math
import re
from datetime import date

from .common import BUG_CODE as BUG, ID, ISSUE_CODE as ISSUE, KEY, PMError

DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_MINE = object()
MAX_GANTT_DEMANDS = 500
MAX_GANTT_DAYS = 92  # pm-server GanttController.php:242-245 拒绝超过 92 个日历日的窗口
USER_SEARCH_LIMIT = 50  # get-user 未传 maxResults 时服务端只返回 5 条（CommonController.php getUserInfo）


def _check(ok, message="PM 业务数据结构不符，不能作为空结果或返回部分结果"):
    if not ok:
        raise PMError("INVALID_RESPONSE", message)


def _input(ok, message):
    if not ok:
        raise PMError("INVALID_INPUT", message)


def _text(record, field):
    value = record.get(field)
    _check(value is None or isinstance(value, str))
    return "" if value is None else value


def _label(record, field):
    value = record.get(field)
    if value is None:
        return ""
    _check(isinstance(value, dict))
    name, fallback = _text(value, "name"), _text(value, "value")
    return name.strip() or fallback.strip()


def _person(value):
    _check(isinstance(value, dict))
    return {"name": _text(value, "name"), "display_name": _text(value, "displayName")}


def _array(value):
    _check(value is None or isinstance(value, list))
    return [] if value is None else value


def _account(value):
    return isinstance(value, str) and re.fullmatch(r"[^\s,\x00-\x1f\x7f]+", value) is not None


def _mine(api):
    user = api.user
    _check(_account(user), "PM 当前会话未返回有效账号")
    return user


def exact_users(api, accounts):
    """Exact account lookup; unlike get-user it has no result cap and no active-status filter
    (pm-server CommonController.php:283-292, EloquentCommonRepository.php:1293-1302)."""
    _input(isinstance(accounts, list) and 0 < len(accounts) <= 100 and len(set(accounts)) == len(accounts)
           and all(_account(name) for name in accounts), "请指定 1 至 100 个不重复的 PM 账号，逗号分隔")
    raw = api.post("/api/issue/get-exact-user", {"text": ",".join(accounts)})
    _check(isinstance(raw, list))
    users = [_person(record) for record in raw]
    folded = {name.casefold() for name in accounts}
    _check(all(u["name"].casefold() in folded and u["display_name"].strip() for u in users), "精确人员查询返回了未请求的账号")
    # 账号排序规则可能不区分大小写，只保留与请求逐字相同的账号。
    return [u for u in users if u["name"] in accounts]


ALL_REQUIREMENTS_VIEW = "1"  # 前端 d=[{view_id:"1",path:"/pages/project/main/list/index"}]，即「全部需求」系统视图


def requirement_view(api):
    """「全部需求」系统视图自带的筛选、分组与排序（前端 954 分块 get-system-view-detail）。"""
    view = api.post("/api/issue/get-system-view-detail", {"view_id": ALL_REQUIREMENTS_VIEW})
    _check(isinstance(view, dict))
    search = [item for item in _array(view.get("search"))
              if isinstance(item, dict) and item.get("key") not in ("project", "text")]
    _check(all(isinstance(item.get("key"), str) for item in search))
    group, order = view.get("group_by") or "", view.get("order_by") or ""
    _check(isinstance(group, str) and isinstance(order, str))
    return search, [name for name in group.split(",") if name], order


def search_requirements(api, text, *, page=1, page_size=50):
    """按「全部需求」视图的搜索框检索；请求体与前端列表一致：view_id/view_type/search/groupby/orderby/page/per_page。"""
    _page_inputs(page, page_size)
    _input(isinstance(text, str) and text.strip() and text == text.strip(), "搜索词不能为空或含首尾空白")
    base, groupby, orderby = requirement_view(api)
    data = api.post("/api/issue/get-list", {
        "view_id": ALL_REQUIREMENTS_VIEW, "view_type": "1",
        "search": base + [{"key": "text", "operation": "=", "values": text}],
        "groupby": groupby, "orderby": orderby, "page": page, "per_page": page_size})
    return _page(data, page)


def _day(value):
    if not isinstance(value, str) or not DAY.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _page_inputs(page, page_size):
    _input(all(type(x) is int and x >= 1 for x in (page, page_size)), "页码与每页数量必须是正整数")


def _page(data, page):
    _check(isinstance(data, dict) and isinstance(data.get("data"), list))
    rows, meta = data["data"], data.get("meta")
    _check(isinstance(meta, dict) and isinstance(meta.get("pagination"), dict))
    pager = {key: meta["pagination"].get(key) for key in ("current_page", "per_page", "total")}
    _check(all(type(value) is int for value in pager.values()))
    _check(pager["current_page"] == page and pager["per_page"] >= 1 and pager["total"] >= 0
           and len(rows) <= min(pager["per_page"], pager["total"]), "PM 分页信息不完整或与请求不符")
    return rows, pager


def _record(api, ref):
    data = api.post("/api/issue/get-detail", {"project": "PM", "issue_key": ref})
    identity = "key" if KEY.fullmatch(ref) else "issue_id"
    _check(isinstance(data, dict) and data.get(identity) == ref, "PM 返回的内部标识与请求不符")
    return data


def _cached(api, key, records):
    if records is None:
        return _record(api, key)
    if key not in records:
        records[key] = _record(api, key)
    return records[key]


def _issue_code(api, key, *, pattern=False, records=None):
    code = _text(_cached(api, key, records), "customfield_12463").strip()
    _check(ISSUE.fullmatch(code) if pattern else code, "需求详情缺少有效业务编号")
    return code


def _quantity(value):
    _check(value is None or isinstance(value, str) or type(value) is int
           or (type(value) is float and math.isfinite(value)))
    return value


def _node(data, level):
    _check(isinstance(data, dict) and level <= 3 and type(data.get("type")) is int and data["type"] == level,
           "甘特图不是人员、需求、排期任务三层结构")
    row = {"type": level, "key": _text(data, "key"), "name": _text(data, "name")}
    _check(row["key"].strip())
    for field in ("issue_key", "priority", "sub_issue_id"):
        if field in data:
            row[field] = _text(data, field)
    # 页面固定输出这三个文本列，缺失时为空串而不是省略。
    row.update((field, _text(data, field)) for field in ("start_time", "end_time", "saturation_rate"))
    row["realWorkload"] = _quantity(data.get("realWorkload", 0))
    if level == 2:
        _check(KEY.fullmatch(row.get("issue_key", "")), "甘特需求缺少内部 issue_key")
    for field in ("id", "sub_task_id", "workload"):
        if field in data:
            row[field] = _quantity(data[field])
    days = data.get("days")
    _check(days is None or isinstance(days, dict))
    row["days"] = {k: _quantity(v) for k, v in (days or {}).items() if _day(k)}
    row["days"].update((k, _quantity(v)) for k, v in data.items() if _day(k))
    row["children"] = [_node(child, level + 1) for child in _array(data.get("children"))]
    return row


def gantt(api, *, user, start, end, page=1, page_size=20, include_paused=False, include_exempt=False, records=None):
    """records: optional key -> detail record cache shared across calls, so each demand's detail is read once."""
    _page_inputs(page, page_size)
    _input(_day(start) and _day(end) and start <= end, "日期必须为有效的 YYYY-MM-DD，结束日不得早于开始日")
    _input((date.fromisoformat(end) - date.fromisoformat(start)).days < MAX_GANTT_DAYS, "排期窗口含两端最多 92 天")
    _input(type(include_paused) is bool and type(include_exempt) is bool, "排期附加筛选必须为布尔值")
    if user is _MINE:
        accounts = [_mine(api)]
    else:
        accounts = [item.strip() for item in user.split(",")] if isinstance(user, str) else []
        _input(accounts and all(_account(name) for name in accounts), "请指定逗号分隔的 PM 账号，不使用显示名")
    data = api.post("/api/statistics/get-user-gannt", {
        "user_name": accounts, "task_time": [start, end], "open_department_id": [], "dept_type": "all-dept",
        "type": 2, "select_cancel": include_paused, "select_white": include_exempt, "page": page, "pre_page": page_size,
    })
    if data == []:
        return {"rows": [], "pagination": {"current_page": page, "per_page": page_size, "total": 0}}
    raw, pagination = _page(data, page)
    rows = [_node(item, 1) for item in raw]
    demands = [demand for person in rows for demand in person["children"]]
    keys = dict.fromkeys(demand["issue_key"] for demand in demands)
    if len(keys) > MAX_GANTT_DEMANDS:
        raise PMError("LIMIT_EXCEEDED", "单页排期关联需求超过 500 个；请缩小日期或人员范围")
    codes = {key: _issue_code(api, key, records={} if records is None else records) for key in keys}
    for demand in demands:
        demand["issue_code"] = codes[demand["issue_key"]]
        for task in demand["children"]:
            task["issue_code"] = demand["issue_code"]
    return {"rows": rows, "pagination": pagination}


BUG_ROW = {"id": "issue_id", "bug_code": "customfield_12500", "assignee": "customfield_12600",
           "todo_user": "customfield_12601", "issue_key": "customfield_12501", "issue_code": "customfield_12604"}


def bugs(api, *, user=None, issue=None, page=1, page_size=50):
    _page_inputs(page, page_size)
    _input(user is not None or issue is not None, "至少指定 --mine、--user 或 --issue 之一")
    _input(issue is None or isinstance(issue, str) and (KEY.fullmatch(issue) or ISSUE.fullmatch(issue)),
           "关联需求必须是完整的 SY-P/B/T 业务编号或 PM 内部 key")
    if user is _MINE:
        user = _mine(api)
    _input(user is None or _account(user), "缺陷处理人只能是单个 PM 账号")
    key = issue if issue and KEY.fullmatch(issue) else None
    code = _issue_code(api, key, pattern=True) if key else issue
    conditions = [("customfield_12600", "~", user), ("customfield_12604", "~", code),
                  ("issuetype", "=", ["Bug"]), ("text", "=", "")]
    data = api.post("/api/issue/get-list", {
        "view_id": "7", "view_type": "1", "project": "PM", "groupby": [], "orderby": "created DESC,priority ASC",
        "search": [{"key": k, "operation": op, "values": v} for k, op, v in conditions if v is not None],
        "page": page, "per_page": page_size,
    })
    raw, pagination = _page(data, page)
    rows = []
    for item in raw:
        _check(isinstance(item, dict) and item.get("issuetype") == "Bug")
        row = {k: _text(item, k) for k in ("key", "summary", "status", "priority", "reporter", "created", "updated")}
        row.update((k, _text(item, field)) for k, field in BUG_ROW.items())
        _check(KEY.fullmatch(row["key"]) and row["bug_code"].strip() and row["summary"].strip() and row["status"].strip())
        _check((not code or row["issue_code"] == code) and (not key or row["issue_key"] == key),
               "缺陷关联的需求与请求不符，不能将模糊匹配作为精确结果")
        rows.append(row)
    result = {"rows": rows, "pagination": pagination}
    if user:
        result["user"] = user
    if code:
        result["issue_code"] = code
    return result


ISSUE_DATES = {"deadline": "12490", "review": "12465", "planned_review": "12635", "development_start": "10960",
               "planned_start": "10904", "planned_release": "10822", "released": "12464", "baseline_start": "12631",
               "baseline_test": "12632", "baseline_release": "12633", "planned_close": "11900"}
BUG_DATES = {"confirmed_at": "12739", "resolved_at": "11705", "closed_at": "11315"}


def detail(api, kind, ref, records=None):
    _input(kind in ("requirement", "bug"), "不支持的 PM 详情类型")
    _input(isinstance(ref, str) and (KEY.fullmatch(ref) or ID.fullmatch(ref)), "详情只接受 PM 内部 key 或正整数 ID")
    return detail_of(_cached(api, ref, records), kind, api.origin)


def detail_of(item, kind, origin):
    bug = kind == "bug"
    key, id_ = _text(item, "key"), _text(item, "issue_id")
    summary, issue_type, status = _text(item, "summary"), _label(item, "issuetype"), _label(item, "status")
    _check(KEY.fullmatch(key) and ID.fullmatch(id_) and summary.strip() and issue_type and status)
    code = _text(item, "customfield_12500" if bug else "customfield_12463").strip()
    if not code or code == "-":
        code = ""
    else:
        _check((BUG if bug else ISSUE).fullmatch(code), "详情缺少有效业务编号")
    _check((issue_type == "Bug") == bug, "详情类型与请求不符")
    view = "bug" if bug else "project"
    result = {
        "key": key, "id": id_, "summary": summary, "type": issue_type, "status": status, "priority": _label(item, "priority"),
        "url": f"{origin}/pages/{view}/main/list/index?issue_id={key}",
        "description_html": _text(item, "customfield_10929" if bug else "customfield_10801"),
        "created": _text(item, "created"), "updated": _text(item, "updated"),
    }
    for name, field in (("product", "customfield_12455"), ("business", "customfield_12745")):
        if _label(item, field):
            result[name] = _label(item, field)
    if bug:
        result.update(bug_code=code, issue_code=_text(item, "customfield_12604"), issue_key=_text(item, "customfield_12501"))
        if _label(item, "customfield_12499"):
            result["cause"] = _label(item, "customfield_12499")
        singles = {"reporter": "reporter", "product_manager": "customfield_10810"}
        multiples = {"assignees": "12600", "todo_users": "12601", "watchers": "10808"}
        for name, suffix in BUG_DATES.items():
            if _text(item, "customfield_" + suffix):
                result[name] = _text(item, "customfield_" + suffix)
    else:
        versions = _array(item.get("customfield_10971"))
        _check(all(isinstance(v, str) for v in versions))
        result.update(issue_code=code, prd_url=_text(item, "customfield_12483").strip(), versions=versions)
        if _text(item, "customfield_11734").strip():
            result["architecture_url"] = _text(item, "customfield_11734").strip()
        if _label(item, "customfield_10828"):
            result["review_result"] = _label(item, "customfield_10828")
        singles = {"reporter": "reporter", "product_manager": "customfield_10810", "rd_owner": "customfield_10811",
                   "qa_owner": "customfield_10812", "ui_designer": "customfield_10813"}
        multiples = {"product_owners": "12461", "tech_leads": "12462", "todo_users": "12493"}
        result["dates"] = {name: value for name, suffix in ISSUE_DATES.items()
                           if (value := _text(item, "customfield_" + suffix))}
    for name, field in singles.items():
        if item.get(field) is not None:
            result[name] = _person(item[field])
    for name, suffix in multiples.items():
        result[name] = [_person(v) for v in _array(item.get("customfield_" + suffix))]
    return result


def register(subparsers):
    people = subparsers.add_parser("users", help="按关键词查 PM 账号与显示名，或按账号精确查")
    query = people.add_mutually_exclusive_group(required=True)
    query.add_argument("--text", help="姓名或账号片段，最多 50 条")
    query.add_argument("--exact", help="逗号分隔的完整账号，不受 50 条上限影响")
    for name, page_size, help_text in (("user-gantt", 20, "按人员和日期查一页排期"), ("bugs", 50, "按处理人或关联需求查一页缺陷")):
        cmd = subparsers.add_parser(name, help=help_text)
        who = cmd.add_mutually_exclusive_group(required=name == "user-gantt")
        who.add_argument("--mine", action="store_true", help="使用 PM 当前会话账号")
        who.add_argument("--user", help="PM 账号（排期可用逗号分隔多个账号）")
        cmd.add_argument("--page", type=int, default=1)
        cmd.add_argument("--page-size", type=int, default=page_size)
        if name == "user-gantt":
            cmd.add_argument("--start", required=True, metavar="YYYY-MM-DD")
            cmd.add_argument("--end", required=True, metavar="YYYY-MM-DD")
            cmd.add_argument("--include-paused", action="store_true")
            cmd.add_argument("--include-exempt", action="store_true")
        else:
            cmd.add_argument("--issue", help="完整需求业务编号或内部 PM key")
    for name, option in (("issue-detail", "--issue"), ("bug-detail", "--bug")):
        subparsers.add_parser(name, help="按内部 key 或 ID 查详情").add_argument(option, required=True)


def run(api, args):
    if args.command == "users":
        if getattr(args, "exact", None) is not None:
            return exact_users(api, [name.strip() for name in args.exact.split(",")])
        _input(isinstance(args.text, str) and args.text.strip(), "用户搜索词不能为空")
        raw = api.post("/api/issue/get-user", {"text": args.text, "maxResults": USER_SEARCH_LIMIT})
        _check(isinstance(raw, list) and len(raw) <= USER_SEARCH_LIMIT)
        users = [_person(record) for record in raw]
        _check(all(_account(u["name"]) and u["display_name"].strip() for u in users), "人员搜索结果缺少账号或显示名")
        return users
    if args.command == "issue-detail":
        return detail(api, "requirement", args.issue)
    if args.command == "bug-detail":
        return detail(api, "bug", args.bug)
    if args.command in ("bugs", "user-gantt"):
        user = _MINE if args.mine else args.user
        if args.command == "bugs":
            return bugs(api, user=user, issue=args.issue, page=args.page, page_size=args.page_size)
        return gantt(api, user=user, start=args.start, end=args.end, page=args.page, page_size=args.page_size,
                     include_paused=args.include_paused, include_exempt=args.include_exempt)
    raise PMError("INVALID_INPUT", "未知的 PM 查询命令")
