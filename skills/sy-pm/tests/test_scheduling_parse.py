import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_pm import scheduling as pm
from sy_pm.common import PMError

TOLERANT = ('## SY-P-123\n'
            'M4-开发\n'
            '- app端\n'
            '    - 工具栏增加@咨询师 1pd @明桐（董飞）\n'
            '    回复 2pd @明桐（董飞\n'
            '联调 1 @胜凯\n')


class ParseToleranceTests(unittest.TestCase):
    def test_accepts_pd_suffix_missing_bullet_and_open_bracket(self):
        code, tasks = pm.parse(TOLERANT)
        self.assertEqual(code, 'SY-P-123')
        self.assertEqual([task[1] for task in tasks], ['app端 / 工具栏增加@咨询师', 'app端 / 回复', '联调'])
        self.assertEqual([task[2] for task in tasks], ['明桐（董飞）', '明桐（董飞', '胜凯'])
        self.assertEqual([task[3] for task in tasks], [1.0, 2.0, 1.0])

    def test_still_rejects_malformed_lines(self):
        for text in ('## SY-P-123\nM4-开发\napp端\n',
                     '## SY-P-123\nM4-开发\n- 任务 3pd @明桐\n',
                     '## SY-P-123\nM4-开发\n- 任务 1.5 @明桐\n',
                     '## SY-P-123\nM4-开发\n任务 1 @明桐\n- 任务 1 @明桐\n'):
            with self.assertRaises(PMError):
                pm.parse(text)

    def test_person_name_completes_missing_bracket(self):
        self.assertEqual(pm.person_name('明桐（董飞）'), ('明桐', '明桐（董飞）'))
        self.assertEqual(pm.person_name('胜凯（杨胜凯'), ('胜凯', '胜凯（杨胜凯）'))
        self.assertEqual(pm.person_name('利瑶'), ('利瑶', '利瑶'))

    def test_people_verifies_completed_display_name(self):
        api = Mock()
        with patch.object(pm.aggregate, 'resolve_user', return_value={'name': 'yangshengkai', 'display_name': '胜凯（杨胜凯）'}):
            users = pm.people(api, ['胜凯（杨胜凯'])
        self.assertEqual(users['胜凯（杨胜凯']['name'], 'yangshengkai')
        with patch.object(pm.aggregate, 'resolve_user', return_value={'name': 'other', 'display_name': '别人（张三）'}):
            with self.assertRaises(PMError):
                pm.people(api, ['胜凯（杨胜凯'])


if __name__ == '__main__':
    unittest.main()
