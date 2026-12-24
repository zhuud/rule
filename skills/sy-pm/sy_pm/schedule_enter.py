"""Preview and verify the single advertised requirement transition into scheduling."""
import hashlib
import json
import re

from .common import ID, ISSUE_CODE, PMError
from .scheduling import requirement
from .transition import UPDATE


def register(subs):
    cmd = subs.add_parser('schedule-enter', help='预览或执行需求「进入排期」流转', allow_abbrev=False)
    cmd.add_argument('--issue', required=True)
    cmd.add_argument('--execute', metavar='PLAN_HASH')
    cmd.add_argument('--idempotency-key', help='执行时必填，独立于追加排期的键')


def state(api, ref):
    item, detail = requirement(api, ref)
    flag = item.get('is_can_schedule')
    status = item['status'].get('id')
    if (not ISSUE_CODE.fullmatch(detail['issue_code']) or not isinstance(status, str) or not ID.fullmatch(status)
            or type(flag) not in (bool, int, str) or flag not in (0, 1, '0', '1')):
        raise PMError('INVALID_RESPONSE', '需求编号、状态 ID 或可排期标识无效')
    return item, dict(issue=detail['issue_code'], issue_key=detail['key'], issue_id=detail['id'],
                      status_id=status, is_can_schedule=flag in (1, '1'))


def plan(api, ref):
    item, before = state(api, ref)
    if before['is_can_schedule']:
        raise PMError('ALREADY_SCHEDULABLE', '需求已可排期，无需流转')
    rows = item.get('transitions')
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise PMError('INVALID_RESPONSE', '需求动作列表无效')
    matches = [r for r in rows if r.get('name') == '进入排期']
    if len(matches) != 1:
        raise PMError('ACTION_UNAVAILABLE', '未找到唯一的「进入排期」动作')
    row = matches[0]
    tid, target = row.get('id'), row.get('to')
    if (not isinstance(tid, str) or not ID.fullmatch(tid) or sum(str(r.get('id')) == tid for r in rows) != 1
            or row.get('fields') != [] or not isinstance(target, dict) or target.get('name') != '待排期'
            or not isinstance(target.get('id'), str) or not ID.fullmatch(target['id'])):
        raise PMError('UNSUPPORTED', '只支持 ID 唯一、无表单且目标为待排期的动作')
    result = dict(before, action='进入排期', transition_id=tid, target_status_id=target['id'])
    result['plan_hash'] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result


def run(api, args):
    try:
        if args.execute is None and args.idempotency_key is not None:
            raise PMError('INVALID_INPUT', '预览不接受幂等键')
        if args.execute is not None and not re.fullmatch('[0-9a-f]{64}', args.execute):
            raise PMError('INVALID_INPUT', '须提供预览哈希')
        result = plan(api, args.issue)
        if args.execute is None:
            return dict(result, ok=True, outcome='preview', verified=False, steps=[])
        if result['plan_hash'] != args.execute:
            raise PMError('PLAN_CHANGED', '需求或动作已变化，请重新预览')
    except PMError as exc:
        raise PMError(exc.code, str(exc), **{**exc.details, 'steps': [], 'outcome': 'not_attempted'}) from None
    form = {k: result[k] for k in ('issue_id', 'issue_key', 'transition_id')}
    step = dict(action=result['action'], transition_id=result['transition_id'], outcome='unknown')
    failure = dict(target=result['issue_key'], steps=[step], verified=False)
    try:
        api.form(UPDATE, dict(form, project='PM'))
        step['outcome'] = 'succeeded'
        _, current = state(api, result['issue_key'])
        if all(current[k] == result[k] for k in current):
            _, current = state(api, result['issue_key'])
        if (any(current[k] != result[k] for k in ('issue_id', 'issue_key', 'issue'))
                or not current['is_can_schedule'] or current['status_id'] != result['target_status_id']):
            raise PMError('INVALID_RESPONSE', '流转读回不匹配')
    except (PMError, KeyboardInterrupt) as exc:
        reason = getattr(exc, 'code', 'CANCELED')
        if step['outcome'] == 'unknown' and reason in ('IDENTITY_MISMATCH', 'PM_REJECTED', 'AUTH_REQUIRED'):
            step['outcome'] = 'not_attempted' if reason == 'IDENTITY_MISMATCH' else 'rejected'
            raise PMError(reason, str(exc), **failure, outcome=step['outcome']) from None
        outcome = 'unverified' if step['outcome'] == 'succeeded' else 'unknown'
        raise PMError('RECONCILE_REQUIRED', '进入排期未核实，先读回，不重放', **failure, outcome=outcome, reason=reason) from None
    step['outcome'] = 'verified'
    return dict(result, current=current, steps=[step], ok=True, verified=True, outcome='verified')
