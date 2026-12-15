import argparse
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from sy_pm import scheduling as pm
from sy_pm.common import PMError

TEXT = '''## SY-P-123
M4-开发
- app端
    - 工具栏增加@咨询师 0.5 @明桐（董飞）
    - 回复 0.5 @明桐（董飞）
    - 联调 2 @胜凯
'''


class SchedulingTest(unittest.TestCase):
    def test_parse(self):
        code, tasks = pm.parse(TEXT)
        self.assertEqual(code, 'SY-P-123')
        self.assertEqual(tasks[0], ('M4-开发', 'app端 / 工具栏增加@咨询师', '明桐（董飞）', 0.5))
        with self.assertRaises(PMError):
            pm.parse(TEXT.replace('0.5', '0.3'))

    def test_calendar_uses_server_columns_and_existing_end(self):
        api = Mock()
        owner = {'key': 'one', 'name': '负责人', 'type': 1, '2026-12-09': '1.0', '2026-12-11': '',
                 '2026-12-13': '', '2026-12-14': '', 'approval_holiday': [], 'children': [
                     {'key': 'one-PM-12', 'name': '需求', 'type': 2, 'issue_key': 'PM-12', 'children': [
                         {'key': '1', 'name': '既有任务', 'type': 3, 'end_time': '2026-12-09'}]}]}
        api.post.return_value = {'data': [owner], 'meta': {'pagination': {'current_page': 1, 'per_page': 50, 'total': 1}}}
        today = date(2026, 12, 8)
        days = pm.calendars(api, {'one': {}}, today)['one']
        self.assertEqual(pm.allocate(days, 0, 0.5), ('2026-12-11', '2026-12-11', 1))
        self.assertEqual(pm.allocate(days, 1, 0.5), ('2026-12-11', '2026-12-11', 2))
        self.assertEqual(pm.allocate(days, 1, 2), ('2026-12-13', '2026-12-14', 6))
        with self.assertRaises(PMError):
            pm.calendars(api, {'two': {}}, today)
        with self.assertRaises(PMError):
            pm.allocate(days, 5, 1)

    def test_calendar_skips_leave_and_reports_people_outside_gantt(self):
        # approval_holiday 是已批请假（GanttController.php:348-352, 381）；人员甘特只含研发在职人员
        # （EloquentGanntRepository.php:13-64），不在范围时返回 data=[]（GanttController.php:275-277）。
        api = Mock()
        owner = {'key': 'one', 'name': '负责人', 'type': 1, '2026-12-09': '', '2026-12-10': '', '2026-12-11': '',
                 'approval_holiday': {'2026-12-10': 0.5}, 'children': []}
        api.post.return_value = {'data': [owner], 'meta': {'pagination': {'current_page': 1, 'per_page': 50, 'total': 1}}}
        days = pm.calendars(api, {'one': {}}, date(2026, 12, 8))['one']
        self.assertEqual([d.isoformat() for d in days], ['2026-12-09', '2026-12-11'])
        owner['approval_holiday'] = []
        self.assertEqual(len(pm.calendars(api, {'one': {}}, date(2026, 12, 8))['one']), 3)
        for reply in ([], api.post.return_value):
            api.post.return_value = reply
            with self.assertRaises(PMError) as error:
                pm.calendars(api, {'one': {}, 'two': {}}, date(2026, 12, 8))
            self.assertEqual(error.exception.code, 'INVALID_INPUT')

    def test_template_tolerates_milestones_deleted_for_this_issue(self):
        # 删除的里程碑留在 tmp.content 但不进 detail；传 id 只回该记录（EloquentSchedulingRepository.php:493-543）。
        api = Mock()
        api.post.return_value = {'tmp': {'id': 1, 'content': {'3': 'M3-设计', '4': 'M4-开发'}}, 'detail': [
            {'sub_task_id': '4', 'sub_task_name': 'M4-开发', 'list': [{'id': 15, 'describe': 'a'}]}]}
        self.assertEqual(pm.template(api, 12, 15), (1, {'M4-开发': 4}, [(4, {'id': 15, 'describe': 'a'})]))
        api.post.assert_called_once_with(pm.DETAIL, {'issue_id': 12, 'id': 15})
        api.post.return_value['detail'][0]['sub_task_name'] = 'M9-其他'
        with self.assertRaises(PMError):
            pm.template(api, 12)

    def test_preview_and_drift_never_write(self):
        api = Mock()
        result = {'plan_hash': '1' * 64, 'rows': []}
        with TemporaryDirectory() as root, patch.object(pm, 'plan', return_value=(result, True)):
            fields = Path(root) / 'tasks.md'
            fields.write_text(TEXT, encoding='utf-8')
            args = argparse.Namespace(execute=None, fields_file=fields, issue='PM-12')
            self.assertEqual(pm.run(api, args)['outcome'], 'preview')
            args.execute = '0' * 64
            with self.assertRaisesRegex(PMError, '重新预览'):
                pm.run(api, args)
        api.schedule_create.assert_not_called()

    def test_readback_failure_stops_next_row(self):
        api = Mock()
        first = {'issue_id': 12, 'sub_task_id': 3, 'describe': 'a', 'user_name': 'one',
                 'start_time': '2026-12-11', 'end_time': '2026-12-11', 'workload': 0.5}
        result = {'issue': 'SY-P-123', 'plan_hash': '1' * 64,
                  'rows': [{'fields': dict(first, describe=t)} for t in 'abc']}
        api.schedule_create.side_effect = [{'id': 15}, {'id': 16}]
        out = (1, {}, [(3, dict(first, id=15, workload='0.5'))])
        with TemporaryDirectory() as root, patch.object(pm, 'plan', return_value=(result, True)), \
                patch.object(pm, 'template', return_value=out):
            fields = Path(root) / 'tasks.md'
            fields.write_text(TEXT, encoding='utf-8')
            args = argparse.Namespace(execute='1' * 64, fields_file=fields, issue='PM-12')
            with self.assertRaises(PMError) as error:
                pm.run(api, args)
        self.assertEqual(error.exception.code, 'RECONCILE_REQUIRED')
        self.assertEqual([step['outcome'] for step in error.exception.details['steps']], ['verified', 'unknown'])
        self.assertEqual(error.exception.details['unattempted'], 1)
        self.assertEqual(api.schedule_create.call_count, 2)

    def test_save_body_matches_server_whitelist(self):
        # saveScheduling 只保存 id/issue_id/scheme_id/sub_task_id/describe/user_name/... （EloquentSchedulingRepository.php:652）。
        from sy_pm.transport import Session
        session = Session()
        session.auth = Mock()
        fields = {'issue_id': 12, 'scheme_id': 1, 'sub_task_id': 3, 'describe': 'a', 'user_name': 'one',
                  'start_time': '2026-12-11', 'end_time': '2026-12-11', 'workload': 0.5}
        with patch.object(session, '_check_writer'), patch.object(session, '_request', return_value={'id': 15}) as sent:
            self.assertEqual(session.schedule_create(fields), {'id': 15})
        self.assertEqual(sent.call_args.args[1:], ('/api/scheduling/save', fields))
        for extra in ({'id': 9}, {'sub_issue_id': 0}):
            with self.assertRaises(PMError):
                session.schedule_create(dict(fields, **extra))
