"""学生答题卡只供本地定位。合成卡，禁止实际调用模型。"""
import unittest
from unittest.mock import patch

import numpy as np

from core.auto_review import grade_with_review
from core.geometry import decode, encode
from core.ink import ink_reference_page
from core.omr import read, rect
from core.pipeline import grade_template
from core.reposition import relocate_pending
from core.revision_agent import _page_inputs


PAPER = [210, 297]
BOXES = [[x/1000, .4, (x+40)/1000, .43] for x in (100, 155, 210, 265)]


def sheet(letters='', **fields):
    pixels = np.full((1000, 1000, 3), 255, np.uint8)
    for ch, (x, _, u, _) in zip('ABCD', BOXES):
        left, right = round(x*1000), round(u*1000)
        pixels[400:430, left:right] = 0
        if ch not in letters:
            pixels[402:428, left+2:right-2] = 255
            pixels[410:418, left+18:left+22] = 0
    return dict(encode(pixels), pdf_mm=PAPER, **fields)


def question(**fields):
    q = dict(id='omr', page=1, label='1', type='涂卡单选', answer='B', rubric='单选 B',
             confirmed=True, omr_boxes=BOXES, write_box=rect(BOXES), layout_source='manual')
    return {**q, **fields}


def prepared(scan):
    return {1: (scan, {'alignment_checked': True})}


class StudentCardGradingTests(unittest.TestCase):
    def setUp(self):
        self.template = sheet('B', student_card_template=True, paper_reference='physical_blank_v093')
        guard = patch('core.engine.call_model', side_effect=AssertionError('不得外发'))
        self.network = guard.start()
        self.addCleanup(guard.stop)

    def run_card(self, template, scan, q=None, **options):
        config = dict(_grading_mode='precise', _card_judge=True, _tie_breaker={'model': '终审'})
        run = grade_with_review(config, [q or question()], [template], {'mapping': [1]}, PAPER,
                                lambda _: None, prepared=prepared(scan), reviewer={'model': '复核'},
                                scope='all', **options)
        self.network.assert_not_called()
        self.assertIs(run['review_pages']['1'], scan)
        return run['results'][0]

    def test_首人同涂异涂漏涂和多涂只读当前卡(self):
        with patch('core.omr.read', wraps=read) as local, patch('core.card_judge.ask') as judge:
            for scan, text, result in ((self.template, 'B', 'correct'),
                                       (sheet('B'), 'B', 'correct'), (sheet('B'), 'B', 'correct'),
                                       (sheet('A'), 'A', 'incorrect'), (sheet(), '', 'needs_review'),
                                       (sheet('AB'), '', 'needs_review')):
                row = self.run_card(self.template, scan)
                self.assertIsNone(local.call_args.kwargs['baseline'])
                self.assertEqual((row['transcription'], row['verdict']), (text, result))
                if not text:
                    self.assertTrue(row['uncertain'])
                    self.assertFalse(row['is_blank'])
                    self.assertNotIn('score_ratio', row)
            judge.assert_not_called()

    def test_不能把首人的同涂当作标准答案(self):
        self.assertEqual(self.run_card(self.template, self.template, question(answer='D'))['verdict'], 'incorrect')
        for q in (question(answer=''), question(confirmed=False), question(needs_context=True)):
            with self.assertRaisesRegex(ValueError, '重新核对'):
                self.run_card(self.template, self.template, q)

    def test_首人浅涂不能抵消下一人的同一选项(self):
        def stroke(width):
            pixels = decode(sheet())
            pixels[402:428, 161:161+width] = 0
            return dict(encode(pixels), pdf_mm=PAPER)

        template = dict(stroke(6), student_card_template=True, paper_reference='physical_blank_v093')
        self.assertEqual(self.run_card(template, template)['verdict'], 'needs_review')
        row = self.run_card(template, stroke(9))
        self.assertEqual((row['transcription'], row['verdict']), ('B', 'correct'))

    def test_多选与单题重批不减去首人同涂(self):
        q = question(type='涂卡多选', answer='AC', rubric='多选，漏选得半分')
        template = sheet('AC', student_card_template=True)
        for scan, expected in ((template, 'correct'), (sheet('AC'), 'correct'), (sheet('A'), 'partial'),
                               (sheet('BC'), 'incorrect'), (sheet(), 'needs_review')):
            row = self.run_card(template, scan, q, only_ids={'omr'})
            self.assertEqual(row['verdict'], expected)

    def test_旧空白卡保留差分且新标记优先于旧底图字段(self):
        blank = sheet(paper_reference='physical_blank_v093')
        self.assertIs(ink_reference_page(blank), blank)
        with patch('core.omr.read', wraps=read) as local:
            self.assertEqual(self.run_card(blank, sheet('B'))['verdict'], 'correct')
            self.assertIsNotNone(local.call_args.kwargs['baseline'])
        for page in (self.template, dict(self.template, clean_reference=blank, teacher_layout='colour'),
                     dict(self.template, student_consensus=True)):
            self.assertIsNone(ink_reference_page(page))

    def test_正背面分别判断能否差分(self):
        blank = sheet(paper_reference='physical_blank_v093')
        pages = {1: (sheet('B'), {'alignment_checked': True}), 2: (sheet('C'), {'alignment_checked': True})}
        with patch('core.omr.read', wraps=read) as local:
            run = grade_template({}, [question(), question(page=2, id='back')], [self.template, blank],
                                 {'mapping': [1, 2]}, PAPER, lambda _: None, prepared=pages)
        self.assertEqual([call.kwargs['baseline'] is None for call in local.call_args_list], [True, False])
        self.assertEqual([r['transcription'] for r in run['results']], ['B', 'C'])

    def test_混合卡坏框不退回整页好框只送当前学生裁图(self):
        pixels = decode(sheet('A'))
        pixels[640:650, 320:330] = [70, 80, 90]
        scan = dict(encode(pixels), pdf_mm=PAPER)
        writing = dict(id='w', label='2', type='简答', page=1, answer='示例', rubric='按要点给分',
                       prompt='简答', confirmed=True, write_box=[.2, .6, .45, .7])
        missing = dict(writing, id='x', label='3', write_box=None)
        for modes in (None, {'w': 'line', 'x': 'line'}):
            with patch('core.pipeline.read_group', return_value=([], {'w'})) as read_group, \
                    patch('core.ink.analyze_ink', side_effect=AssertionError('不能对学生模板差分')):
                run = grade_template({}, [question(), writing, missing], [self.template], {'mapping': [1]},
                                     PAPER, lambda _: None, prepared=prepared(scan), review_modes=modes)
            self.assertEqual(read_group.call_count, 1)
            _, _, images, ids, *_ = read_group.call_args.args
            self.assertEqual(ids, ['w'])
            self.assertEqual(len(images), 1)
            crop = decode(images[0])
            self.assertLess(crop.shape[0], 1000)
            self.assertTrue(np.any(np.all(crop == [70, 80, 90], axis=2)))
            self.assertEqual(run['results'][2]['verdict'], 'needs_review')
            self.assertFalse(run['results'][2]['is_blank'])

    def test_普通标记学生卡缺框不发送整页和模板(self):
        missing = dict(id='x', label='3', type='简答', page=1, answer='示例', rubric='按要点给分',
                       prompt='简答', confirmed=True)
        with patch('core.pipeline.read_group', side_effect=AssertionError('不得发整页')):
            run = grade_template({}, [question(), missing], [sheet('B', student_card_template=True)],
                                 {'mapping': [1]}, PAPER, lambda _: None, prepared=prepared(sheet('A')))
        self.assertEqual([r['verdict'] for r in run['results']], ['incorrect', 'needs_review'])

    def test_继续复核漏涂不调用终审或手写识别(self):
        scan = sheet()

        def run(**options):
            cfg = dict(_grading_mode='precise', _card_judge=True, _tie_breaker={'model': '终审'})
            return grade_with_review(cfg, [question()], [self.template], {'mapping': [1]}, PAPER,
                                     lambda _: None, prepared=prepared(scan), reviewer={'model': '复核'},
                                     scope='all', **options)

        with patch('core.pipeline.read_group') as reader, patch('core.card_judge.ask') as judge:
            resumed = run(resume_initial=run())
            self.assertEqual(resumed['results'][0]['verdict'], 'needs_review')
            reader.assert_not_called()
            judge.assert_not_called()
            self.network.assert_not_called()

    def test_判断题不得回退到学生模板图(self):
        q = dict(id='tf', label='2', page=1, type='判断题', prompt='判断正误', answer='T',
                 confirmed=True, rubric='选 T', write_box=[.2, .6, .45, .7])
        with patch('core.tf_reader.grade_tf_group', return_value=[]) as tf:
            grade_template({}, [q], [sheet('A', student_card_template=True)], {'mapping': [1]}, PAPER,
                           lambda _: None, prepared=prepared(sheet('B')))
        self.assertIsNone(tf.call_args.args[3])

    def test_自动复核和手动重算不把模板当作空白卷(self):
        scan = sheet()
        run = dict(coordinate_space='template', review_pages={'1': scan}, registrations={'1': {'alignment_checked': True}},
                   results=[dict(id='omr', page=1, position_pending=True, verdict='needs_review')])
        inputs = _page_inputs(run, [question()], [self.template], prepared(scan), {}, {1})
        self.assertEqual(inputs, {})
        with patch('core.reposition.analyze_ink', side_effect=AssertionError('不可按首人补判')):
            self.assertEqual(relocate_pending(run, [question()], [self.template], PAPER, prepared=True), (0, 0))
