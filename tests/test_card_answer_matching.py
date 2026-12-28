"""答题卡答案按已核对的题号匹配。所有图片、填涂和模型结果均为合成数据。"""
import copy
import json
from threading import Event
import unittest
from unittest.mock import Mock, patch

import numpy as np

from core.card_layout import check_key, merge_answers, parse_pasted_answers
from core.card_paper import solve_paper
from core.demo_answers import read_demo
from core.geometry import encode


def slot(number, **fields):
    q = dict(id=f'框{number}', page=1, label=str(number), type='涂卡单选', confirmed=False,
             answer='', needs_context=True, omr_boxes=[[.1, .2, .15, .3]] * 4,
             card_number_pending=False, card_number_source='printed')
    return {**q, **fields}


def printed(number, answer='B', **fields):
    row = dict(group='', label=str(number), page=1, kind='单选', option_count=4,
               answer=answer, needs_context=False, context_note='')
    return {**row, **fields}


class CardAnswerMatchingTests(unittest.TestCase):
    def setUp(self):
        self.page = encode(np.full((90, 65, 3), 255, np.uint8))
        mock = patch('core.engine.call_model')
        self.model = mock.start()
        self.addCleanup(mock.stop)

    def read(self, mode, rows):
        args = (dict(model='模拟'), rows, [self.page], Mock(), Mock(), Event())
        if mode == 'demo':
            return read_demo(*args)
        return solve_paper(*args, electronic_key=mode == 'key', student=mode == 'student')

    def reply(self, *items):
        self.model.return_value = json.dumps({'items': items}, ensure_ascii=False), {}

    def test_任一题待核号整批停止且无需付费请求(self):
        for flag in (dict(card_number_pending=True), dict(card_number_source='pending')):
            rows = [slot(1), slot(2, page=2, confirmed=True, answer='C', **flag)]
            original = copy.deepcopy(rows)
            for mode in ('demo', 'paper', 'key', 'student'):
                with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, '第 2 步核对题号'):
                    self.read(mode, rows)
            for operation in (lambda: parse_pasted_answers('1.A', rows),
                              lambda: merge_answers(rows, [slot(1, answer='A')]),
                              lambda: check_key(None, rows, external=True)):
                with self.assertRaisesRegex(ValueError, '第 2 步核对题号'):
                    operation()
            self.model.assert_not_called()
            self.assertEqual(rows, original)

    def test_明确题号或范围不能回退为按行填入(self):
        for text in ('7.B', '（7） B', '第7题：B', '7 B', '7-7 B', '7-9 ABC', '1-3 AB', '1-1 AB', '1. AE'):
            rows = [slot(1)]
            with self.subTest(text=text):
                self.assertEqual(parse_pasted_answers(text, rows), 0)
                self.assertFalse(rows[0]['answer'])
        rows = [slot(1, type='简答', omr_boxes=[])]
        self.assertEqual(parse_pasted_answers('8. 一种说法', rows), 0)
        self.assertEqual(parse_pasted_answers('1. 5-3=2', rows), 1)
        self.assertEqual(rows[0]['answer'], '5-3=2')

    def test_范围按实际编号取值跳过缺框和重号(self):
        rows = [slot(4), slot(1), slot('01', id='重复框'), slot(3)]
        self.assertEqual(parse_pasted_answers('1~4: A B C D', rows), 2)
        self.assertEqual([q['answer'] for q in rows], ['D', '', '', 'C'])
        rows = [slot(1), slot(2), slot(3)]
        self.assertEqual(parse_pasted_answers('1-2 AB  2.C  3.D', rows), 2)
        self.assertEqual([q['answer'] for q in rows], ['A', '', 'D'])

    def test_跨组同号先核实整段(self):
        rows = [slot(i,group='一') for i in (1,2)] + [slot(i,group='二·任务一') for i in (1,2,3)]
        before = copy.deepcopy(rows)
        for text in ('1-5 AABBA','3. A','一：1. A\n二·任务一：1-4 ABAB',
                     '一：1. A\n二·任务一：1. A 2. E','一：1. A\n二：1. B'):
            with self.assertRaises(ValueError):
                parse_pasted_answers(text,rows)
            self.assertEqual(rows,before)
        self.assertEqual(parse_pasted_answers('一：1-2 AA\n二·任务一：1-3 BBA',rows),5)
        self.assertEqual(''.join(q['answer'] for q in rows),'AABBA')

    def test_整叠卡无题号序列只允许从一开始连续对应(self):
        for numbers in ((1, 3), (2, 1), (2, 3), (1, 1)):
            for text in ('AB', 'A\nB', '一\n二'):
                rows = [slot(i) for i in numbers]
                if text.startswith('一'):
                    for q in rows:
                        q.update(omr_boxes=[], type='简答')
                self.assertEqual(parse_pasted_answers(text, rows), 0)
                self.assertFalse(any(q['answer'] for q in rows))
        rows = [slot(1), slot(2, type='简答', omr_boxes=[]), slot(3)]
        self.assertEqual(parse_pasted_answers('AB', rows), 0)
        self.assertEqual(parse_pasted_answers('ABC', [slot(1), slot(2), slot(3)]), 3)

    def test_普通卡原有范围多选填空及按行录入仍可用(self):
        rows = [slot(1), slot(2), slot(6, type='填空', omr_boxes=[]), slot(9)]
        for q in rows:
            q.pop('card_number_pending')
            q.pop('card_number_source')
        self.assertEqual(parse_pasted_answers('1-2 AB  6. town  9. CA', rows), 4)
        self.assertEqual([q['answer'] for q in rows], ['A', 'B', 'town', 'AC'])
        self.assertEqual(rows[-1]['type'], '涂卡多选')
        self.assertEqual(parse_pasted_answers('AB', [dict(label='7'), dict(label='8')]), 2)

    def test_保留已确认题且不挪用其序列位置(self):
        fixed = slot(1, answer='C', confirmed=True, needs_context=False, rubric='教师规则')
        rows = [copy.deepcopy(fixed), slot(2)]
        self.assertEqual(parse_pasted_answers('AB', rows), 1)
        self.assertEqual(rows[0], fixed)
        self.assertEqual(rows[1]['answer'], 'B')
        merge_answers(rows, [slot(1, answer='A'), slot(2, answer='A')])
        with patch('core.omr.read', return_value=('A', [], '本地读取')):
            check_key(np.zeros((10, 10), np.uint8), rows)
        self.assertEqual(rows[0], fixed)
        self.assertEqual(rows[1]['answer'], 'B')

    def test_合并重号或不匹配失败时不能先覆盖部分答案(self):
        for incoming in ([slot(1, answer='A'), slot(1, answer='C')],
                         [slot(1, answer='A'), slot(3, answer='B')]):
            rows = [slot(1), slot(2)]
            original = copy.deepcopy(rows)
            with self.assertRaises(ValueError):
                merge_answers(rows, incoming)
            self.assertEqual(rows, original)

    def test_教师核号后所有来源只认新题号不认旧框编号(self):
        rows = [slot(8, card_number_source='teacher', id='旧框1'), slot(2, confirmed=True, answer='D')]
        for mode in ('paper', 'student', 'key', 'demo'):
            with self.subTest(mode=mode):
                self.reply(printed(1), printed(2, 'A'))
                with self.assertRaises(ValueError):
                    self.read(mode, rows)
                self.reply(printed(2, 'A'), printed(8, 'C'))
                out = self.read(mode, rows)['questions']
                self.assertEqual(out[1], rows[1])
                self.assertEqual(out[0]['id'], '旧框1')
                self.assertEqual(out[0]['answer'], 'C')
                self.assertFalse(out[0]['confirmed'])
                self.assertNotIn('旧框1', self.model.call_args.args[1])
                self.assertFalse(rows[0]['answer'])

    def test_示范卡缺号重号选项不符或涂黑冲突都不补填(self):
        def local(_, group, external, **options):
            group[0]['answer'] = 'B'
        with patch('core.demo_answers.check_key', side_effect=local):
            for items in ([], [printed(3)], [printed(1), printed(1)], [printed(1, option_count=3)],
                          [printed(1, 'C')], [printed(1, 'Z')], [printed(1, needs_context=True)]):
                self.reply(*items)
                with self.subTest(items=items), self.assertRaises(ValueError):
                    self.read('demo', [slot(1)])
            legacy = dict(id='x', page=1, label='1', type='涂卡单选', omr_boxes=slot(1)['omr_boxes'])
            for raw in ('{"answers":{"y":"B"}}', '{"answers":{"x":"B","x":"A"}}'):
                self.model.return_value = raw, {}
                with self.assertRaises(ValueError):
                    self.read('demo', [legacy])

    def test_不能单用几何位置或学生模板填答案(self):
        rows = [slot(1)]
        with patch('core.omr.read', return_value=('B', [], '本地读取')) as read:
            for external in (True, False):
                check_key(np.zeros((10, 10), np.uint8), rows, external=external)
            read.assert_not_called()
        self.assertFalse(rows[0]['answer'])
        self.page['student_card_template'] = True
        for mode in ('paper', 'student', 'key', 'demo'):
            with self.assertRaises(ValueError):
                self.read(mode, rows)
        self.model.assert_not_called()

    def test_示范卡仅在题号和选项数吻合后用实际涂黑交叉核对(self):
        rows = [slot(1)]
        self.reply(printed(1, 'A'))
        with patch('core.card_layout.rails', return_value=([rows[0]['omr_boxes']], [])), \
                patch('core.omr.read', return_value=('B', [], '本地识别')) as local:
            with self.assertRaises(ValueError):
                self.read('demo', rows)
            local.assert_called_once()
            self.reply(printed(1, 'B'))
            out = self.read('demo', rows)['questions'][0]
            self.assertEqual(out['answer'], 'B')
            self.assertFalse(out['confirmed'])
