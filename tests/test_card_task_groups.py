"""按大题、任务和组内题号绑定。只用合成卡及模拟模型返回。"""
import copy
import json
from threading import Event
import unittest
from unittest.mock import Mock, patch

import numpy as np

from core.card_paper import _group, _key, solve_paper
from core.demo_answers import read_demo
from core.geometry import encode


def example():
    rows, items = [], []
    groups = [('一', '第一大题', 5, ''), ('二·任务一', '二、任务一', 4, 'AB'),
              ('二·任务二', '第二大题任务2', 6, ''), ('三·任务一', '3-1', 4, 'ABCD'),
              ('三·任务二', '三·任务二', 3, 'AB')]
    for index, (group, printed, size, letters) in enumerate(groups):
        for number in range(1, size + 1):
            row = dict(id=f'框{len(rows)+1}', group=group, label=str(number), page=1,
                       type='涂卡单选' if letters else '填空', confirmed=False, answer='',
                       needs_context=True, card_number_source='printed', card_number_pending=False)
            if letters:
                row['omr_boxes'] = [[.1 + .1*i, .2, .15 + .1*i, .25] for i in range(len(letters))]
            rows.append(row)
            answer = letters[(number + index) % len(letters)] if letters else f'填空{index}-{number}'
            items.append(dict(group=printed, label=str(number), page=1, answer=answer,
                              kind='单选' if letters else '其他', option_count=len(letters),
                              needs_context=False, context_note=''))
    return rows, items


class CardTaskGroups(unittest.TestCase):
    modes = ('原题', '学生卷', '电子答案', '示范卡')

    def setUp(self):
        self.page = encode(np.full((100, 90, 3), 255, np.uint8))
        mock = patch('core.engine.call_model')
        self.model = mock.start()
        self.addCleanup(mock.stop)

    def run_source(self, mode, rows, items):
        self.model.return_value = (json.dumps({'items': items}, ensure_ascii=False), {})
        args = (dict(model='模拟'), rows, [self.page], Mock(), Mock(), Event())
        if mode == '示范卡':
            return read_demo(*args)['questions']
        return solve_paper(*args, student=mode == '学生卷', electronic_key=mode == '电子答案')['questions']

    def test_各种任务写法同一编号且不能丢失任务层级(self):
        for value in ('二·任务一', '二、任务一', '第二大题任务1', '2-1', '２－１',
                      '第二大题：任务一', '二、任务一、单选', '二 · 任务 1', '二、Task 1'):
            self.assertEqual(_group(value), '二·任务一')
        self.assertEqual(_key(dict(label='二、任务一、01（2）')), ('二·任务一', '1(2)'))
        self.assertIsNone(_key(dict(group='二·任务二', label='二、任务一、1')))
        self.assertIsNone(_key(dict(group='二', label='二、任务一、1')))
        self.assertNotEqual(_group('二、任务一、任务二'), '二·任务一')
        self.assertNotEqual(_group('二、任务不清'), '二')
        self.assertEqual(_group('一、选择题'), '一')

    def test_示范卡同号只补对应任务空题且保留其他题原样(self):
        rows, items = example()
        for q in rows:
            q.update(answer='已有',rubric='自定规则',confirmed=False)
        rows[5].update(answer='',card_number_source='teacher')
        before = copy.deepcopy(rows)
        result = self.run_source('示范卡', rows, items[::-1])
        self.assertEqual(result[:5]+result[6:],before[:5]+before[6:])
        self.assertEqual(result[5]['answer'],items[5]['answer'])
        self.assertEqual(result[5]['rubric'],'自定规则')
        prompt = self.model.call_args.args[1]
        targets = json.loads(prompt.split('题型、选项数：')[-1])
        self.assertEqual(targets,[['二·任务一','1','单选',2]])
        # 不能先过滤已有答案，导致同组重号误成唯一匹配。
        rows[6]['label'] = rows[5]['label']
        with self.assertRaisesRegex(ValueError,'唯一对应'):
            self.run_source('示范卡', rows, items)
        self.model.assert_called_once()

    def test_五组二十二题模型逆序逐题绑定(self):
        rows, items = example()
        original = copy.deepcopy(rows)
        self.assertEqual(len(items), 22)
        for mode in self.modes:
            with self.subTest(mode=mode):
                result = self.run_source(mode, rows, items[::-1])
                self.assertEqual([q['answer'] for q in result], [item['answer'] for item in items])
                self.assertEqual([(q['id'], q['group'], q['label']) for q in result],
                                 [(q['id'], q['group'], q['label']) for q in original])
                self.assertTrue(all(not q['confirmed'] and not q['needs_context'] for q in result))
                prompt = self.model.call_args.args[1]
                for part in ('二·任务一', '二·任务二', '三·任务一', '三·任务二', '组内', '跨任务'):
                    self.assertIn(part, prompt)
                self.assertEqual(rows, original)

    def test_缺组重复或缺题不能借用其他任务的同号答案(self):
        rows, items = example()
        replies = copy.deepcopy(items)
        replies[5]['group'] = '二'
        replies[9]['group'] = ''
        replies.append(dict(items[15], group='第三大题任务1', answer='D'))
        del replies[19]
        for mode in self.modes:
            with self.subTest(mode=mode):
                result = self.run_source(mode, rows, replies[::-1])
                for i, q in enumerate(result):
                    if i in (5, 9, 15, 19):
                        self.assertFalse(q['answer'])
                        self.assertTrue(q['needs_context'])
                    else:
                        self.assertEqual(q['answer'], items[i]['answer'])

    def test_唯一小题也不能跨层级匹配(self):
        rows, items = example()
        for mode in self.modes:
            for target, source in (('', '2-1'), ('二', '二、任务一'), ('二·任务一', '二'),
                                   ('二·任务一', ''), ('二·任务一', '二、任务二')):
                with self.subTest(mode=mode, target=target, source=source), self.assertRaises(ValueError):
                    self.run_source(mode, [dict(rows[5], group=target)], [dict(items[5], group=source)])

    def test_手工分组的示范卡不依赖整叠标记(self):
        rows, items = example()
        for q in rows:
            q.pop('card_number_source')
            q.pop('card_number_pending')
        result = self.run_source('示范卡', rows, items[::-1])
        self.assertEqual([q['answer'] for q in result], [i['answer'] for i in items])

    def test_旧卡无任务时保留唯一匹配和缺组保护(self):
        rows, items = example()
        for mode in self.modes:
            result = self.run_source(mode, [dict(rows[0], group='')], [items[0]])
            self.assertEqual(result[0]['answer'], items[0]['answer'])
            with self.assertRaises(ValueError):
                self.run_source(mode, [rows[0]], [items[0], dict(items[0], group='')])

    def test_直接传入待核题号仍在请求前阻止(self):
        rows, items = example()
        rows[-1]['card_number_pending'] = True
        for mode in self.modes:
            with self.assertRaisesRegex(ValueError, '第 2 步核对题号'):
                self.run_source(mode, rows, items)
        self.model.assert_not_called()
