"""Edit or delete exactly one existing requirement schedule entry by id; preview by default."""
import hashlib
import json
import re

from . import reads
from .common import ID, PMError
from .scheduling import DATE, positive, requirement, template

COMMANDS = frozenset(('schedule-edit', 'schedule-del'))
CHANGES = ('describe', 'user_name', 'start_time', 'end_time', 'workload')
SYNCED = ('user_name', 'start_time', 'end_time', 'workload')
WORKLOADS = (0.5, 1.0, 1.5, 2.0)
SERVER_SYNC = ('plan_start_time', 'plan_tc_time', 'plan_test_time', 'plan_online_time', 'plan_workload_total')
PERMISSION = ('服务端只校验 PM 登录态，以及该 id 属于此需求且未删除（AuthToken.php:94-108、IssueDisassemble.php:71-82），'
              '不按角色或负责人限制；本命令另外绑定预览后的本人身份并在发送前做 identity_guard')
RECALC = ('服务端随后重读本需求全部未删除排期，以调用者身份回写需求：计划开发开始/提测/联调/测试起止/上线日期、'
          '前端/后端/测试/总计划与实际工作量、测开比、上线工作量、排期参与人（EloquentSchedulingRepository.php:44-260）；'
          '若调用者在 Jira 无权编辑该需求，回写被静默跳过而排期改动仍生效')
DASHBOARD = '服务端推送工作台待办同步队列（EloquentSchedulingRepository.php:209、775）'


def register(subs):
    for name, help_text in (('schedule-edit', '预览或按 id 修改一条既有需求排期（高风险）'),
                            ('schedule-del', '预览或按 id 删除一条既有需求排期（高风险，不可恢复）')):
        cmd = subs.add_parser(name, help=help_text, allow_abbrev=False)
        cmd.add_argument('--issue', required=True, help='需求业务编号、内部 key、数字 ID 或需求页面链接')
        cmd.add_argument('--id', required=True, help='排期记录 ID（user-gantt 任务行或 schedule-add 回执中的 id）')
        if name == 'schedule-edit':
            cmd.add_argument('--describe', help='新描述，1 至 200 字')
            cmd.add_argument('--user', help='新负责人 PM 账号（精确查证）')
            cmd.add_argument('--start', metavar='YYYY-MM-DD', help='新开始日；改日期须同时给 --workload')
            cmd.add_argument('--end', metavar='YYYY-MM-DD', help='新结束日；改日期须同时给 --workload')
            cmd.add_argument('--workload', help='新工时：0.5、1、1.5 或 2 人天')
        cmd.add_argument('--execute', metavar='PLAN_HASH', help='用预览返回的 plan_hash 明确执行')
        cmd.add_argument('--idempotency-key', help='执行时必填；网络失败不换键重试')


def _entry(api, issue_id, entry_id):
    """Read one live entry fresh; temp-detail with id returns only that entry's milestone (EloquentSchedulingRepository.php:458-607)."""
    _, groups, rows = template(api, issue_id, entry_id)
    names = {ident: name for name, ident in groups.items()}
    found = [(group, row) for group, row in rows if str(row.get('id')) == str(entry_id)]
    if not found:
        return None
    if len(rows) != 1 or str(found[0][1].get('issue_id')) != str(issue_id):
        raise PMError('INVALID_RESPONSE', 'PM 按 id 读取排期返回了多条或其他需求的记录')
    group, row = found[0]
    return dict(row, milestone=names[group])


def _workload(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _changes(api, args, before):
    wanted = {}
    if args.describe is not None:
        if not args.describe.strip() or len(args.describe) > 200 or args.describe != args.describe.strip():
            raise PMError('INVALID_INPUT', '--describe 须为 1 至 200 字且无首尾空白')
        wanted['describe'] = args.describe
    if args.user is not None:
        found = reads.exact_users(api, [args.user])
        if len(found) != 1:
            raise PMError('NOT_FOUND' if not found else 'AMBIGUOUS', f'--user 不是唯一的 PM 账号：{args.user}', candidates=found)
        wanted['user_name'] = found[0]['name']
    for option, field in (('start', 'start_time'), ('end', 'end_time')):
        value = getattr(args, option)
        if value is not None:
            if not (isinstance(value, str) and DATE.fullmatch(value) and reads._day(value)):
                raise PMError('INVALID_INPUT', f'--{option} 须为有效的 YYYY-MM-DD')
            wanted[field] = value
    if args.workload is not None:
        load = _workload(args.workload)
        if load not in WORKLOADS:
            raise PMError('INVALID_INPUT', '--workload 只能是 0.5、1、1.5 或 2（服务端拒绝超过 2 天）')
        wanted['workload'] = load
    if not wanted:
        raise PMError('INVALID_INPUT', '至少指定一项要修改的字段')
    after = {k: before.get(k) for k in CHANGES}
    after.update(wanted)
    if not (reads._day(after['start_time']) and reads._day(after['end_time']) and after['start_time'] <= after['end_time']):
        raise PMError('INVALID_INPUT', '修改后起止日须为有效日期且结束日不早于开始日')
    changed = {k: v for k, v in wanted.items() if (_workload(before.get(k)) != v if k == 'workload' else before.get(k) != v)}
    if not changed:
        raise PMError('INVALID_INPUT', '指定的值与当前排期相同，无需修改')
    if ({'start_time', 'end_time'} & set(changed)) and 'workload' not in wanted:
        # 改日期而不传工时时服务端按节假日表重算工时（EloquentSchedulingRepository.php:1375-1409），结果无法在预览确定。
        raise PMError('INVALID_INPUT', '修改起止日时须同时给出 --workload')
    if 'workload' in wanted and {'start_time', 'end_time'} & set(changed):
        changed['workload'] = wanted['workload']
    return changed


def plan(api, args):
    if not (isinstance(args.id, str) and ID.fullmatch(args.id)):
        raise PMError('INVALID_INPUT', '--id 须为排期记录的正整数 ID')
    _, detail = requirement(api, args.issue)
    issue_id = positive(detail['id'])
    entry_id = int(args.id)
    before = _entry(api, issue_id, entry_id)
    if before is None:
        raise PMError('NOT_FOUND', '排期记录不存在、已删除或不属于该需求')
    result = {'action': 'delete' if args.command == 'schedule-del' else 'edit', 'issue': detail['issue_code'],
              'issue_key': detail['key'], 'url': detail['url'], 'id': entry_id, 'before': before, 'permission': PERMISSION}
    if args.command == 'schedule-del':
        result['request'] = {'issue_id': issue_id, 'scheme_id': positive(before.get('scheme_id')), 'id': entry_id}
        result['after'] = None
        result['side_effects'] = [
            '记录软删除（is_del=1），PM 没有恢复接口；不传 is_last，不删除所在里程碑（EloquentSchedulingRepository.php:809-880）',
            RECALC, '若删除的是本需求最后一条排期，排期参与人清空、各工作量归零，计划日期保留原值（EloquentSchedulingRepository.php:65-203）',
            DASHBOARD, '服务端写入一条排期删除操作日志（SchedulingController.php:89-91）']
    else:
        changed = _changes(api, args, before)
        result['request'] = {'id': entry_id, 'issue_id': issue_id, **changed}
        result['after'] = dict(before, **changed)
        result['diff'] = {k: {'before': before.get(k), 'after': v} for k, v in changed.items()}
        effects = ['记录原地更新，PM 不保留旧值、没有撤销接口；不传 scheme_id/sub_task_id/status，不移动里程碑、不触发状态流转（EloquentSchedulingRepository.php:611-800）']
        if set(changed) & set(SYNCED):
            effects += [RECALC, DASHBOARD]
        else:
            effects.append('只改描述时服务端不回写需求字段（EloquentSchedulingRepository.php:748-751）')
        result['side_effects'] = effects
    result['plan_hash'] = hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return result


def _matches(row, request):
    for key, value in request.items():
        if key in ('id', 'issue_id'):
            if str(row.get(key)) != str(value):
                return False
        elif key == 'workload':
            if _workload(row.get(key)) != value:
                return False
        elif row.get(key) != value:
            return False
    return True


def run(api, args):
    steps = []
    try:
        if args.execute is not None and not re.fullmatch(r'[0-9a-f]{64}', args.execute):
            raise PMError('INVALID_INPUT', '--execute 须为预览返回的 plan_hash')
        if args.execute is None and args.idempotency_key is not None:
            raise PMError('INVALID_INPUT', '--idempotency-key 只与 --execute 一起使用')
        result = plan(api, args)
        if args.execute is None:
            return dict(result, ok=True, outcome='preview', verified=False, steps=steps)
        if result['plan_hash'] != args.execute:
            raise PMError('PLAN_CHANGED', '排期记录或计划在预览后已变化；重新预览，不写入')
    except PMError as exc:
        raise PMError(exc.code, str(exc), **{**exc.details, 'outcome': 'not_attempted', 'verified': False, 'steps': steps}) from None
    request = result['request']
    step = {'action': result['action'], 'id': result['id'], 'outcome': 'unknown'}
    steps.append(step)
    failure = dict(target=result['issue_key'], id=result['id'], steps=steps, verified=False)
    try:
        if result['action'] == 'delete':
            response = api.schedule_delete(request)
        else:
            response = api.schedule_update(request)
    except PMError as exc:
        if exc.code == 'IDENTITY_MISMATCH':
            step['outcome'] = 'not_attempted'
            raise PMError(exc.code, str(exc), **failure, outcome='not_attempted') from None
        if exc.code in ('PM_REJECTED', 'AUTH_REQUIRED'):
            step['outcome'] = 'rejected'
            raise PMError(exc.code, str(exc), **exc.details, **failure, outcome='rejected') from None
        raise PMError('RECONCILE_REQUIRED', '写请求结果未知；按 id 读回核对，不重放', reason=exc.code, **failure, outcome='unknown') from None
    except KeyboardInterrupt:
        raise PMError('RECONCILE_REQUIRED', '写请求被中断；按 id 读回核对，不重放', reason='CANCELED', **failure, outcome='unknown') from None
    step['outcome'] = 'succeeded'
    sync = {k: response[k] for k in SERVER_SYNC
            if isinstance(response, dict) and isinstance(response.get(k), (str, int, float)) and response[k] != ''}
    try:
        current = _entry(api, request['issue_id'], result['id'])
    except PMError as exc:
        if not (exc.code == 'INVALID_RESPONSE' and result['action'] == 'delete' and _no_entries(api, request['issue_id'], result['id'])):
            raise PMError('RECONCILE_REQUIRED', '已提交但读回失败；按 id 人工核对，不重放', reason=exc.code, **failure, outcome='unverified') from None
        current = None
    ok = current is None if result['action'] == 'delete' else current is not None and _matches(current, request)
    if not ok:
        raise PMError('RECONCILE_REQUIRED', '已提交但读回与计划不符；按 id 人工核对，不重放', **failure, outcome='unverified', current=current)
    step['outcome'] = 'verified'
    return dict(result, ok=True, outcome='verified', verified=True, steps=steps, current=current, requirement_sync=sync)


def _no_entries(api, issue_id, entry_id):
    """Once the last entry is gone, temp-detail indexes a missing record and answers data=[] (EloquentSchedulingRepository.php:466-530)."""
    try:
        return api.post('/api/scheduling/temp-detail', {'issue_id': issue_id, 'id': entry_id}) == []
    except PMError:
        return False
