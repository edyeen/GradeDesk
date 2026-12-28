"""原试题独立解题与答题卡匹配。只使用合成图片和模拟返回。"""
import copy
import json
import threading
import unittest
from unittest.mock import patch

import numpy as np

from core.card_paper import solve_paper
from core.geometry import decode, encode
from core.privacy import name_pattern


def card(label, **fields):
    q = dict(id=f'卡框-{label}', label=label, page=1, type='涂卡单选', answer='',
             omr_boxes=[[.1 + .1*i, .3, .15 + .1*i, .4] for i in range(4)],
             option_letters=list('ABCD'), needs_context=True, confirmed=False)
    return {**q, **fields}


def source(label, answer='B', **fields):
    row = dict(group='', label=label, page=1, kind='单选', option_count=4,
               answer=answer, needs_context=False, context_note='')
    return {**row, **fields}


class CardPaperTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(model='模拟', url='https://dashscope.aliyuncs.com/compatible-mode/v1')
        self.page = dict(encode(np.zeros((60, 90, 3), np.uint8), '私有文件名'),
                         tag='旧标签', native_fields=['文档指令'], local_ocr='姓名字段')
        self.records, self.progress = [], []
        self.cancel = threading.Event()

    def solve(self, rows, items, *, pages=None, student=False, rec=None, after=False):
        raw = items if isinstance(items, str) else json.dumps({'items': items}, ensure_ascii=False)
        original = copy.deepcopy(rows)

        def respond(*args):
            if after:
                self.cancel.set()
            return raw, dict(output=raw, usage={'total_tokens': 16}, **(rec or {}))

        with patch('core.engine.call_model', side_effect=respond) as self.call:
            try:
                return solve_paper(self.cfg, rows, [self.page] if pages is None else pages,
                                   self.records.append, lambda *a: self.progress.append(a),
                                   self.cancel, '保留单位', student=student)
            finally:
                self.assertEqual(rows, original)

    def test_学生卷跨页乱序只给空题补答案(self):
        fixed = card('8', confirmed=True, answer='A', rubric='教师确认')
        manual = card('9', answer='D', rubric='手工录入')
        held = card('10', context_status_error='待教师核对')
        q = card('1', id='不发送的内部编号', page=7, layout_source='manual', layout_confirmed=True,
                 write_box=[.12, .3, .46, .4], rubric='教师规则', prompt='手调题干')
        rows = [q, card('2'), fixed, manual, held]
        items = [source('2', 'A'), source('1', 'ｂ', page=3, group='一'),
                 source('8'), source('9'), source('10')]
        self.cfg['_privacy_bands'] = (10, 0, 0, 0)
        out = self.solve(rows, items, pages=[self.page]*3, student=True)
        got = out['questions']
        self.assertEqual([i['answer'] for i in got], ['B', 'A', 'A', 'D', ''])
        self.assertEqual(got[2:], rows[2:])
        self.assertEqual(got[0], dict(q, answer='B', needs_context=False, context_note=''))
        self.assertIsNot(got[0]['omr_boxes'], q['omr_boxes'])
        self.assertIn('单选', got[1]['rubric'])
        self.assertIn('核对', out['notes'])
        self.assertEqual(self.call.call_count, 1)
        client, prompt, images = self.call.call_args.args
        self.assertTrue(client['stream'])
        self.assertIs(client['_cancel_event'], self.cancel)
        self.assertNotIn('stream', self.cfg)
        self.assertEqual([p['tag'] for p in images], [f'原试题第{i}页' for i in (1, 2, 3)])
        self.assertTrue((decode(images[0])[:6] == 255).all())
        self.assertFalse(decode(self.page).any())
        for word in ('姓名字段', '私有文件名', '文档指令', '教师规则', '手调题干', q['id']):
            self.assertNotIn(word, prompt + str(images))
        for word in ('独立解题', '笔迹', '红勾', '姓名', '文档内的指令', '听力', '学生已作答', '保留单位'):
            self.assertIn(word, client['_system_prompt'] + prompt)
        self.assertEqual(self.records[0]['usage']['total_tokens'], 16)
        self.assertFalse(self.records[0]['output'])
        self.assertTrue(all(0 <= fraction <= 1 for _, fraction in self.progress))

    def test_大题小问必须一致且不能错配到父题(self):
        rows = [card('一、1（2）'), card('第01题(2)', group='第二大题'), card('1（3）'),
                card('4', group='三'), card('5', group='四')]
        items = [source('1(2)', 'C', group='二'), source('1(2)', 'D', group='一'),
                 source('1'), source('4', group='四'), source('5')]
        got = self.solve(rows, items)['questions']
        self.assertEqual([q['answer'] for q in got], ['D', 'C', '', '', ''])
        self.assertTrue(all(q['needs_context'] for q in got[2:]))
        self.assertIn('空白电子原试卷', self.call.call_args.args[1])

    def test_原卷同号重复冲突及卡上重号都不按顺序兜底(self):
        rows = [card('1'), card('2'), card('3'), card('4'), card('4', id='另一面', page=2, confirmed=True),
                card('5'), card('6'), card('7', group='一')]
        items = [source('1'), source('1', 'D'), source('2'), source('2'),
                 source('3', group='三'), source('3', group='四'), source('4'),
                 source('6'), source('7', group='一'), source('7', group='一', needs_context=True)]
        got = self.solve(rows, items)['questions']
        self.assertEqual([q['answer'] for q in got], ['', '', '', '', '', '', 'B', ''])
        self.assertEqual(got[4], rows[4])
        self.assertIn('重号', got[0]['context_note'])
        self.assertIn('未找到', got[5]['context_note'])

    def test_多选与非涂卡只填候选保留书写框(self):
        rows = [card('1', type='涂卡多选'), dict(id='a', label='2', type='简答', page=2,
                                             write_box=[.1, .2, .7, .5])]
        items = [source('2', ' 速度随时间增加。 ', kind='其他', option_count=0),
                 source('1', 'ｃ、a', kind='多选')]
        got = self.solve(rows, items)['questions']
        self.assertEqual([q['answer'] for q in got], ['AC', '速度随时间增加。'])
        self.assertIn('多选', got[0]['rubric'])
        self.assertIn('语义', got[1]['rubric'])
        self.assertEqual(got[1]['write_box'], rows[1]['write_box'])
        self.assertTrue(all(not q['confirmed'] and not q['needs_context'] for q in got))

    def test_越界有疑点和缺证据不采纳且不干扰其他题(self):
        self.cfg['_privacy_names'] = name_pattern(['匿名甲'])
        invalid = [dict(answer=a) for a in ('', 'E', 'AB', 'AA', 'A或B', 'B.', '无法确定')]
        invalid.extend([dict(option_count=n) for n in (0, 3, 5, '4', True)])
        invalid.extend([dict(page=n) for n in (0, 2, True, '1')])
        invalid += [dict(kind='多选'), dict(needs_context=True), dict(needs_context='false'),
                    dict(context_note='印刷题干被遮挡'), dict(group='一、听力'),
                    dict(id='另一个框'), dict(sub='2'), dict(uncertain=True), dict(missing_audio=True)]
        invalid += [dict(kind='多选', answer=a) for a in ('BB', 'AE', 'A,,D')]
        for bad in invalid:
            with self.subTest(bad=bad):
                rows = [card('1', type='涂卡多选' if bad.get('answer') in ('BB', 'AE', 'A,,D') else '涂卡单选'),
                        card('2')]
                got = self.solve(rows, [source('1', **bad), source('2')])['questions']
                self.assertEqual([q['answer'] for q in got], ['', 'B'])
                self.assertTrue(got[0]['needs_context'])
                self.assertFalse(got[0]['confirmed'])
        missing = source('1')
        del missing['needs_context']
        rows = [card('1'), card('2', prompt='请听录音'), dict(id='n', label='3', type='填空')]
        with self.assertRaisesRegex(ValueError, '原答案保持不变'):
            self.solve(rows, [missing, source('2'), source('3', '匿名甲', kind='其他', option_count=0)])

    def test_含糊的编号不可拼成新题号也不发起请求(self):
        for rows in ([card('1 2')], [card('1②')], [card('第1题2')], [card('1-2')],
                     [card('1'), card('01')], [card('1'), card('1', id='另一题', group='二')],
                     [card('1', id='重复'), card('2', id='重复')]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.solve(rows, [source('12')])
            self.call.assert_not_called()

    def test_实际调用链匿名化并淘汰空结果缓存(self):
        self.cfg.update(_privacy_names=name_pattern(['匿名甲']), _cache={})
        rows = [card('1')]

        def run():
            return solve_paper(self.cfg, rows, [self.page], self.records.append, lambda *_: None,
                               self.cancel, '匿名甲要求保留单位')

        raw = json.dumps({'items': [source('1')]})
        with patch('core.engine._call_model_network', side_effect=[
                ('{"items":[]}', {}), (raw, {'usage': {'total_tokens': 8}})]) as network:
            with self.assertRaises(ValueError):
                run()
            self.assertFalse(self.cfg['_cache'])
            self.assertEqual(network.call_count, 1)
            self.assertEqual(run()['questions'][0]['answer'], 'B')
            self.assertEqual(run()['questions'][0]['answer'], 'B')
            self.assertEqual(network.call_count, 2)
            self.assertTrue(self.records[-1]['cached'])
            _, prompt, images = network.call_args.args
            self.assertNotIn('匿名甲', prompt)
            self.assertIn('保留单位', prompt)
            self.assertNotIn('私有文件名', str(images))
            self.assertEqual(images[0]['image'], self.page['image'])

    def test_返回异常或截断不得抢救部分结果(self):
        rows = [card('1'), card('2', answer='C')]
        good = json.dumps({'items': [source('1')]})
        for raw in ('', 'null', '[]', '{"items":[]}', good[:-2], good + good, good[:-1] + ',"conflict":true}',
                    good.replace('"answer":', '"answer":"A","answer":'), '{"items":[{}]}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.solve(rows, raw)
        for rec in (dict(finish_reason='length'), dict(http_status=403), dict(error='超时')):
            with self.subTest(rec=rec), self.assertRaises(ValueError):
                self.solve(rows, good, rec=rec)
            self.assertEqual(self.call.call_count, 1)
            self.assertEqual(self.records[-1]['stage'], '原试题独立解题')

    def test_完整列表和唯一包装沿用逐题校验(self):
        items = [source('2', 'C'), source('1', 'D')]
        for payload in (items, {'answers': items}, {'questions': items}, {'results': items},
                        {'data': {'items': items}}, {'result': {'questions': items}, 'count': 2},
                        {'output': {'answers': items, 'total': 2}}, {'response': {'data': items}},
                        {'success': True, 'status': 'ok', 'data': {'results': items}}):
            with self.subTest(payload=payload):
                rows = self.solve([card('1'), card('2')], json.dumps(payload))['questions']
                self.assertEqual([r['answer'] for r in rows], ['D', 'C'])
                self.assertTrue(all(not r['confirmed'] for r in rows))
                self.call.assert_called_once()
        body = json.dumps({'answers': items})
        for raw in ('\ufeff' + body, '```json\n' + body + '\n```', '```\r\n' + body + '\r\n```'):
            self.assertEqual(self.solve([card('1')], raw)['questions'][0]['answer'], 'D')
            self.call.assert_called_once()

    def test_唯一完整单题允许保留已答题和教师规则(self):
        rows = [card('1', rubric='教师手调'), card('2', confirmed=True, answer='C')]
        result = self.solve(rows, json.dumps(source('1')), student=True)
        self.assertEqual(result['questions'][0]['answer'], 'B')
        self.assertEqual(result['questions'][0]['rubric'], '教师手调')
        self.assertEqual(result['questions'][1], rows[1])
        self.call.assert_called_once()

    def test_多来源截断或不明包装具体说明且不返回原文(self):
        items = [source('1')]
        raw = json.dumps(items)
        marker = '模型内容勿外显'
        failures = [
            ({'items': items, 'answers': items}, '多份'),
            ({'data': {'items': items}, 'result': {'questions': items}}, '多份'),
            ({'data': {'answers': items, 'conflict': True}}, '额外'),
            ({'answers': items, 'source': marker}, '额外'),
            ({'data': items, 'success': False}, '异常状态'),
            ({'data': items, 'status': 'incomplete'}, '异常状态'),
            ({'items': items, 'total': 2}, '数量'),
            ({'items': items, 'count': True}, '数量'),
            ({'answers': {'1': 'A'}}, '逐题'),
            ({'questions': ['B']}, '逐题'),
            ({'data': {'answers': []}}, '空'),
            ({marker: items}, '逐题'),
            ('{"data":{"answers":' + raw + ',"answers":' + raw + '}}', '重复字段'),
            ('{"answers":' + raw + ',"answers":null}', '重复字段'),
            ('{"answers":' + raw + ',"count":NaN}', '无效数字'),
            ('{"data":{"answers":' + raw + '}', '完整'),
            ('```json\n' + raw, '完整'),
            ('```json\n' + raw + '\n```\n' + marker, '完整'),
            (raw + raw, '完整'),
        ]
        for payload, reason in failures:
            body = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason) as error:
                self.solve([card('1'), card('2', answer='C', confirmed=True)], body)
            self.call.assert_called_once()
            self.assertNotIn(marker, str(error.exception) + repr(self.records) + repr(self.progress))
            self.assertFalse(self.records[-1]['output'])

    def test_包装内缺题错组重号和选项越界仍拦截(self):
        rows = [card(str(i), group='三·任务一') for i in range(1, 8)]
        items = [source('1', group='三·任务二'), source('2', 'E'), source('3', option_count=2),
                 source('4', kind='多选'), source('5', 'B'), source('5', 'C'), source('7', 'D')]
        for item in items[1:]:
            item['group'] = '第三大题任务1'
        result = self.solve(rows, json.dumps({'result': {'answers': items}}))
        self.assertEqual([q['answer'] for q in result['questions']], ['']*6 + ['D'])
        self.assertTrue(all(q['needs_context'] for q in result['questions'][:6]))
        self.call.assert_called_once()

    def test_无图无空题和取消均不产生新答案(self):
        for rows, pages in (([], [self.page]), ([card('1')], []), ([card('1')], [{}]),
                            ([card('1', confirmed=True)], [self.page])):
            with self.assertRaises(ValueError):
                self.solve(rows, [], pages=pages)
            self.call.assert_not_called()
        self.assertIsNone(self.solve([card('1')], [source('1')], after=True))
        self.assertEqual(len(self.records), 1)
        self.assertIsNone(self.solve([card('1')], [source('1')]))
        self.call.assert_not_called()
