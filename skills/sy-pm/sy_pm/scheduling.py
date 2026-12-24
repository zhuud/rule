"""Plan append-only PM scheduling from a Markdown task list."""
import hashlib
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from . import aggregate, reads
from .common import ID, ISSUE_CODE, PMError
from .flow import SHANGHAI

DETAIL = '/api/scheduling/temp-detail'
TASK = re.compile(r'(.+?)\s+(0\.5|1(?:\.0)?|2(?:\.0)?)(?:[pP][dD])?\s+@([^@]+)')
DATE = re.compile(r'\d{4}-\d{2}-\d{2}')
FIELDS = ('describe', 'user_name', 'start_time', 'end_time', 'workload')


def register(subs):
    cmd = subs.add_parser('schedule-add', help='预览或追加 Markdown 排期', allow_abbrev=False)
    cmd.add_argument('--issue', required=True, help='需求业务编号、内部 key、数字 ID 或需求页面链接')
    cmd.add_argument('--file', dest='fields_file', required=True, help='含需求编号、里程碑及任务的 UTF-8 Markdown')
    cmd.add_argument('--execute', metavar='PLAN_HASH', help='用预览返回的 plan_hash 明确执行')
    cmd.add_argument('--idempotency-key', help='执行时必填；网络失败不换键重试')
    lst = subs.add_parser('schedule-list', help='列出某需求现有排期记录（只读）', allow_abbrev=False)
    lst.add_argument('--issue', required=True, help='需求业务编号、内部 key、数字 ID 或需求页面链接')
    lst.add_argument('--milestone', help='只列该里程碑（PM 模板中的全名）')


def parse(text):
    code = milestone = group = None
    tasks = []
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        bullet = line.startswith('- ')
        value = line[2:].strip() if bullet else line
        match = TASK.fullmatch(value)
        if line.startswith('## ') and not code and not milestone and ISSUE_CODE.fullmatch(line[3:]):
            code = line[3:]
        elif code and re.match(r'M\d+[-－]', line) and not raw[0].isspace() and not match:
            milestone, group = line, None
        elif not code or not milestone:
            raise PMError('INVALID_INPUT', f'第 {i} 行须为需求编号、里程碑或任务')
        elif match:
            title, load, user = match.groups()
            description = f'{group} / {title}' if group and raw[0].isspace() else title
            user = user.strip()
            if len(description) > 200 or not user:
                raise PMError('INVALID_INPUT', f'第 {i} 行不是「- 任务 工时 @负责人」')
            tasks.append((milestone, description, user, float(load)))
            if not raw[0].isspace():
                group = None
        elif bullet and not raw[0].isspace() and value and '@' not in value:
            group = value
        else:
            raise PMError('INVALID_INPUT', f'第 {i} 行不是「- 任务 工时 @负责人」')
    if not tasks or len(tasks) > 50 or len({task[:3] for task in tasks}) != len(tasks):
        raise PMError('INVALID_INPUT', '须有 1 至 50 条任务，同里程碑和负责人下的任务描述不得重复')
    return code, tasks


def positive(value):
    if type(value) not in (str, int) or not ID.fullmatch(str(value)):
        raise PMError('INVALID_RESPONSE', 'PM 排期响应缺少有效的记录或模板 ID')
    return int(value)


def requirement(api, ref):
    """把 --issue（业务编号、内部 key、数字 ID 或需求页面链接）解析成需求详情；业务编号须唯一。"""
    kind, ident = aggregate.classify(ref)
    if kind not in ('auto', 'requirement'):
        raise PMError('INVALID_INPUT', '--issue 须为需求业务编号、内部 key、数字 ID 或需求页面链接')
    code = ident if ISSUE_CODE.fullmatch(ident) else None
    if code:
        ident = aggregate.resolve_requirement_code(api, code)
    item = reads._record(api, ident)
    detail = reads.detail_of(item, 'requirement', api.origin)
    if code and detail['issue_code'] != code:
        raise PMError('INVALID_RESPONSE', '需求详情的业务编号与请求不符；请核对编号或改用内部 key')
    return item, detail


def template(api, issue_id, record_id=None):
    # 本需求删除的里程碑不出现在 detail，但仍留在 tmp.content；传 id 时只返回该记录所在里程碑
    # （pm-server EloquentSchedulingRepository.php:493-543）。
    data = api.post(DETAIL, {'issue_id': issue_id} if record_id is None else {'issue_id': issue_id, 'id': record_id})
    rows, groups = [], {}
    try:
        scheme = positive(data['tmp']['id'])
        for group in data['detail']:
            name = group['sub_task_name']
            ident = positive(group['sub_task_id'])
            records = group['list']
            if data['tmp']['content'].get(str(ident)) != name or name in groups or not isinstance(records, list):
                raise ValueError
            groups[name] = ident
            rows.extend((ident, record) for record in records)
        if any(not isinstance(row, dict) for _, row in rows):
            raise ValueError
    except (TypeError, AttributeError, KeyError, ValueError):
        raise PMError('INVALID_RESPONSE', 'PM 排期模板或既有记录结构不完整') from None
    return scheme, groups, rows


def day(text):
    if isinstance(text, str) and DATE.fullmatch(text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass
    raise PMError('INVALID_RESPONSE', 'PM 排期含无效日期')


def calendars(api, accounts, today):
    end = today + timedelta(weeks=12)
    response = api.post('/api/statistics/get-user-gannt', {
        'user_name': list(accounts), 'task_time': [today.isoformat(), end.isoformat()], 'open_department_id': [],
        'dept_type': 'all-dept', 'type': 2, 'select_cancel': True, 'select_white': True, 'page': 1, 'pre_page': 50,
    })
    rows, pagination = ([], None) if response == [] else reads._page(response, 1)
    if pagination is not None and pagination['total'] != len(rows):
        raise PMError('INVALID_RESPONSE', '人员排期分页不完整')
    result = {}
    for row in rows:
        node = reads._node(row, 1)
        account = node['key']
        if account not in accounts or account in result:
            raise PMError('INVALID_RESPONSE', '人员排期与请求不一致')
        # 日期列已去掉节假日；当天有已批请假（approval_holiday）的也不排（GanttController.php:348-352, 381）。
        leave = row.get('approval_holiday')
        if leave == []:
            leave = {}
        if not isinstance(leave, dict) or not all(isinstance(k, str) for k in leave):
            raise PMError('INVALID_RESPONSE', '人员请假数据结构不符')
        working = sorted(day(key) for key in node['days'] if key not in leave)
        booked = [day(task['end_time']) for demand in node['children'] for task in demand['children']]
        latest = max(booked, default=today - timedelta(days=1))
        available = [d for d in working if latest < d < end and today <= d]
        if not available:
            raise PMError('LIMIT_EXCEEDED', f'{account} 没有可确认的后续工作日；不按普通周历推算')
        result[account] = available
    missing = sorted(set(accounts) - set(result))
    if missing:
        # 人员甘特只含研发部门、非白名单部门的在职人员（EloquentGanntRepository.php:13-64）。
        raise PMError('INVALID_INPUT', f'PM 人员甘特不包含负责人 {"、".join(missing)}；无法确认其工作日')
    return result


def allocate(days, cursor, load):
    if load == 0.5:
        first = last = cursor // 2
        next_cursor = cursor + 1
    else:
        first = (cursor + 1) // 2
        last = first + int(load) - 1
        next_cursor = 2 * (last + 1)
    if last >= len(days):
        raise PMError('LIMIT_EXCEEDED', '系统返回的后续工作日不足，未生成完整计划')
    return days[first].isoformat(), days[last].isoformat(), next_cursor


BRACKETS = {'（': '）', '(': ')'}


def person_name(raw):
    """返回（搜索词, 期望显示名）；负责人缺右括号时按同型括号补全。"""
    name = raw.strip()
    closed = re.fullmatch(r'(.*?)[（(]([^（）()]+)[）)]', name)
    if closed:
        return closed.group(1).strip(), name
    opened = re.fullmatch(r'(.*?)([（(])([^（）()]+)', name)
    if opened:
        head, bracket, tail = opened.groups()
        return head.strip(), f'{head}{bracket}{tail}{BRACKETS[bracket]}'
    return name, name


def people(api, names):
    """解析负责人账号；带括号的全名（缺右括号时先补全）须与 PM 显示名一致。"""
    normalize_brackets = str.maketrans('（）', '()')
    users = {}
    for name in dict.fromkeys(names):
        search, expected = person_name(name)
        user = aggregate.resolve_user(api, search)
        if expected != search and user['display_name'].translate(normalize_brackets) != expected.translate(normalize_brackets):
            raise PMError('INVALID_INPUT', f'负责人全名与 PM 匹配结果不一致：{name}')
        users[name] = user
    return users


def plan(api, ref, text, today):
    code, tasks = parse(text)
    item, detail = requirement(api, ref)
    if detail['issue_code'] != code:
        raise PMError('INVALID_INPUT', 'Markdown 需求编号与 PM 详情不符')
    issue_id = positive(detail['id'])
    scheme, groups, existing = template(api, issue_id)
    users = people(api, [task[2] for task in tasks])
    accounts = {u['name']: u for u in users.values()}
    days = calendars(api, accounts, today)
    cursors = dict.fromkeys(accounts, 0)
    existing_keys = {(m, str(r.get('describe')), str(r.get('user_name'))) for m, r in existing}
    items, keys = [], set()
    for milestone, title, user, workload in tasks:
        if milestone not in groups:
            raise PMError('INVALID_INPUT', f'PM 当前模板不包含里程碑：{milestone}')
        account = users[user]['name']
        key = groups[milestone], title, account
        if key in existing_keys or key in keys:
            raise PMError('INVALID_INPUT', f'已有同名排期或输入重复：{title}（{account}）')
        keys.add(key)
        start, end, cursors[account] = allocate(days[account], cursors[account], workload)
        items.append({'milestone': milestone, 'display_name': users[user]['display_name'], 'fields': {
            'issue_id': issue_id, 'scheme_id': scheme, 'sub_task_id': groups[milestone],
            'describe': title, 'user_name': account, 'start_time': start, 'end_time': end, 'workload': workload}})
    result = {'issue': code, 'issue_key': detail['key'], 'url': detail['url'], 'rows': items}
    result['plan_hash'] = hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return result, item.get('is_can_schedule')


def verified(rows, ident, fields):
    for group, row in rows:
        if group != fields['sub_task_id'] or str(row.get('id')) != str(ident):
            continue
        try:
            return (all(row.get(k) == fields[k] for k in FIELDS if k != 'workload')
                    and float(row.get('workload')) == fields['workload'])
        except (TypeError, ValueError):
            return False
    return False


ROW_FIELDS = ('id', 'describe', 'user_name', 'start_time', 'end_time', 'workload', 'status', 'status_txt')


def list_run(api, args):
    """只读列出某需求现有排期记录，按里程碑分组；改删前用它把范围列给用户确认。"""
    _, detail = requirement(api, args.issue)
    _, groups, rows = template(api, positive(detail['id']))
    if args.milestone is not None and args.milestone not in groups:
        raise PMError('INVALID_INPUT', f'PM 当前模板不包含里程碑：{args.milestone}')
    milestones = []
    for name, ident in groups.items():
        if args.milestone is not None and name != args.milestone:
            continue
        milestones.append({'milestone': name,
                           'rows': [{field: row.get(field) for field in ROW_FIELDS}
                                    for group, row in rows if group == ident]})
    return {'ok': True, 'issue': detail['issue_code'], 'issue_key': detail['key'], 'url': detail['url'],
            'total': sum(len(item['rows']) for item in milestones), 'milestones': milestones}


def run(api, args):
    steps = []
    try:
        if args.execute is not None and not re.fullmatch(r'[0-9a-f]{64}', args.execute):
            raise PMError('INVALID_INPUT', '--execute 须为排期预览返回的 plan_hash')
        with Path(args.fields_file).open('rb') as f:
            raw = f.read(65537)
        if len(raw) > 65536:
            raise PMError('INVALID_INPUT', '排期文件不得超过 64 KiB')
        result, writable = plan(api, args.issue, raw.decode('utf-8-sig'), datetime.now(SHANGHAI).date())
        if args.execute is None:
            return dict(result, ok=True, outcome='preview')
        if result['plan_hash'] != args.execute:
            raise PMError('PLAN_CHANGED', '当前计划与已确认预览不同；重新预览，不写入')
        if type(writable) not in (bool, int, str) or writable not in (True, 1, '1'):
            raise PMError('PM_REJECTED', '需求的「是否可排期」不是「是」；请先预览 schedule-enter --issue <需求>')
    except (PMError, OSError, UnicodeError) as exc:
        code, message = (exc.code, str(exc)) if isinstance(exc, PMError) else ('INVALID_INPUT', '无法读取 UTF-8 排期文件')
        details = exc.details if isinstance(exc, PMError) else {}
        raise PMError(code, message, **{**details, 'outcome': 'not_attempted', 'steps': steps}) from None
    for row in result['rows']:
        fields = row['fields']
        step = {'describe': fields['describe'], 'outcome': 'unknown'}
        steps.append(step)
        try:
            response = api.schedule_create(fields)
            ident = positive(response.get('id') if isinstance(response, dict) else None)
            step['id'] = ident
            if not verified(template(api, fields['issue_id'], ident)[2], ident, fields):
                raise PMError('RECONCILE_REQUIRED', '新增记录未能按计划完整读回')
            step['outcome'] = 'verified'
        except (PMError, KeyboardInterrupt) as exc:
            reason = exc.code if isinstance(exc, PMError) else 'CANCELED'
            raise PMError('RECONCILE_REQUIRED', '排期执行已停止；按已确认行和当前行读回核对，不重放',
                          target=result['issue'], reason=reason, steps=steps, unattempted=len(result['rows']) - len(steps)) from None
    return dict(result, ok=True, outcome='verified', steps=steps)
