import unittest
from unittest.mock import Mock

from sy_pm import cli, schedule_enter
from sy_pm.common import PMError


class EnterTest(unittest.TestCase):
    def setUp(self):
        self.api = Mock(origin='https://pm.example.invalid')
        self.action = dict(name='进入排期', id='12', fields=[], to=dict(name='待排期', id='9'))
        self.item = dict(key='PM-2', issue_id='3', customfield_12463='SY-B-1', summary='样例',
                         issuetype=dict(name='快发需求'), status=dict(name='待排期', id='8'),
                         is_can_schedule=False, transitions=[self.action])
        self.api.post.return_value = self.item
        self.args = cli.parser().parse_args(['schedule-enter', '--issue', 'PM-2'])

    def preview(self):
        result = schedule_enter.run(self.api, self.args)
        self.api.form.assert_not_called()
        self.args.execute = result['plan_hash']

    def test_verified(self):
        self.preview()
        self.api.post.side_effect = [self.item, dict(self.item, status=dict(name='待排期', id='9'), is_can_schedule=True)]
        self.assertTrue(schedule_enter.run(self.api, self.args)['verified'])
        self.api.form.assert_called_once_with('/api/issue/update-status', dict(project='PM', issue_key='PM-2',
                                               issue_id='3', transition_id='12'))

    def test_refuse_unsafe(self):
        for changes in [dict(is_can_schedule=True), dict(is_can_schedule=None), dict(transitions=[]),
                        dict(transitions=[self.action]*2), dict(transitions=[dict(self.action, fields=[{}])]),
                        dict(transitions=[dict(self.action, to=dict(name='暂停', id='9'))])]:
            self.api.post.return_value = dict(self.item, **changes)
            with self.assertRaises(PMError):
                schedule_enter.run(self.api, self.args)
        self.api.form.assert_not_called()

    def test_changed(self):
        self.preview()
        self.action['id'] = '13'
        with self.assertRaises(PMError) as err:
            schedule_enter.run(self.api, self.args)
        self.assertEqual(err.exception.code, 'PLAN_CHANGED')
        self.api.form.assert_not_called()

    def test_same_label_not_enough(self):
        self.preview()
        self.api.post.side_effect = [self.item, dict(self.item, is_can_schedule=True)]
        with self.assertRaises(PMError) as err:
            schedule_enter.run(self.api, self.args)
        self.assertEqual(err.exception.details['outcome'], 'unverified')
        self.api.form.assert_called_once()

    def test_stale_first_read_does_not_resubmit(self):
        self.preview()
        updated = dict(self.item, status=dict(name='待排期', id='9'), is_can_schedule=True)
        self.api.post.side_effect = [self.item, self.item, updated]
        self.assertTrue(schedule_enter.run(self.api, self.args)['verified'])
        self.api.form.assert_called_once()

    def test_unknown(self):
        self.preview()
        self.api.form.side_effect = PMError('REQUEST_ERROR', 'timeout')
        with self.assertRaises(PMError) as err:
            schedule_enter.run(self.api, self.args)
        self.assertEqual(err.exception.details['outcome'], 'unknown')
        self.api.form.assert_called_once()
