"""自拟数学练习，以匿名合成纸面和固定回包检查本地判分。"""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core import engine, regrade, subjects
from core.auto_review import grade_with_review, merge_auto_review
from core.card_judge import adjudicate
from core.choices import choice_key, choice_verdict
from core.dual_review import _merge, reconcile_tie
from core.geometry import encode
from core.layout import review_issue
from core.math_grading import math_questions
from core.ownership import math_neighbor_owns
from core.review_cleanup import repair_saved_review
from core.spelling import spelling_spec
from server.student_ai_review import _prediction


PAPER = [195, 270]
BOX = [.18, .28, .32, .34]
RIGHT = [.325, .28, .47, .34]
Q = dict(id='a', page=1, label='1', type='计算填空题', answer='4', prompt='计算 2+2。',
         confirmed=True, needs_context=False, layout_confirmed=True, layout_source='manual',
         write_box=BOX, bbox=BOX, mark_x=.25, mark_y=.31, rubric='按题意判分。')
MATH = next(p for p in subjects.SUBJECT_PRESETS if p['name'] == '数学')


def question(**kwargs):
    return dict(dict(Q, _grading_preset='数学 v1.1'), **kwargs)


def read(text, **kwargs):
    return dict(dict(id='a', transcription=text, is_blank=False, uncertain=False,
                     answer_bbox=[.21, .29, .235, .31]), **kwargs)


def vote(text, verdict, reason='依据题意核对。', **kwargs):
    return dict(read(text), verdict=verdict, reason=reason, page=1, mark_box=BOX, **kwargs)


def run_paper(qs, replies, *, digits=('4',), precise=False, student=True):
    white = np.full((1200, 866, 3), 255, np.uint8)
    cv2.line(white, (155, 396), (480, 396), (0, 0, 0), 2)
    scan = white.copy()
    for digit, x in zip(digits, (286, 190)):
        cv2.putText(scan, digit, (x, 375), 0, .82, (0, 0, 0), 2)
    page = encode(scan)
    template = dict(encode(scan if student else white), pdf_mm=PAPER)
    if student:
        template['answer_mode'] = 'student'
    cfg = dict(model='first', _grading_mode='precise' if precise else 'fast')
    reviewer = dict(model='second') if precise else None
    reg = dict(accepted=True, alignment_checked=True, residual_px=0.)
    answers = [(json.dumps(dict(items=items)), {}) for items in replies]
    with patch('core.engine.call_model', side_effect=answers) as model:
        run = grade_with_review(cfg, qs, [template], dict(mapping=[1], pages=[page]), PAPER,
                                lambda _: None, prepared={1: (page, reg)}, reviewer=reviewer, scope='all')
    return run, [len(call.args[2]) for call in model.call_args_list]


class MathGradingTests(unittest.TestCase):
    def test_数学量不按英文备选词但真单选保留(self):
        unit = dict(Q, type='单位填空题', prompt='米每秒的符号。', answer='m/s', rubric='单位符号必须拼写正确。')
        raw = deepcopy(unit)
        q, = math_questions({'subject_pack': MATH}, [unit])
        self.assertEqual(unit, raw)
        self.assertIsNone(spelling_spec(q))
        self.assertIsNone(spelling_spec(dict(q, _grading_preset='数学 v1.2')))
        self.assertEqual(spelling_spec(dict(Q, type='单词拼写', answer='run/walk'))[0], ['run', 'walk'])
        for text, verdict in [('m', 'incorrect'), ('s', 'incorrect'), ('m/s', 'correct')]:
            with self.subTest(text=text):
                run, sizes = run_paper([q], [[read(text, literal_chars=list(text))],
                                             [dict(id='a', verdict=verdict, reason='按完整单位核对')]])
                self.assertEqual(sizes, [1, 0])
                self.assertEqual(run['results'][0]['verdict'], verdict)
        unit = question(type='单位选择填空', answer='m', rubric='要求区分大小写。')
        self.assertIsNone(choice_verdict(unit, read('M')))
        self.assertIsNone(choice_verdict(dict(unit, type='选择题', answer='A'), read('a')))
        for real in [question(type='单选题', answer='A'),
                     question(type='单位选择题', answer='B', rubric='选项不区分大小写。'),
                     dict(unit, answer='A', prompt='选择长度单位 A.m B.kg'),
                     dict(unit, answer='A', option_letters=['A', 'B'])]:
            self.assertEqual(choice_key(real), real['answer'])
            self.assertEqual(choice_verdict(real, read(real['answer'].lower()))['verdict'], 'correct')
            self.assertEqual(choice_verdict(real, read('C'))['verdict'], 'incorrect')

    def test_复判不能丢数学符号或大小写(self):
        for a, b in [('2²', '22'), ('2³', '23'), ('-5', '5'), ('+5', '5'), ('20%', '20'),
                     ('5mg', '5Mg'), ('30°', '30')]:
            q = question(type='应用题（简答）', answer=a)
            first, second = vote(a, 'needs_review'), vote(b, 'incorrect')
            with self.subTest(a=a, b=b):
                rows, fixed = merge_auto_review([first], [second], [q], {'a': 'line'})
                self.assertEqual(fixed, 0)
                self.assertTrue(review_issue(rows[0]))
                for precise in (False, True):
                    pending, state = _merge(first, second, q, precise=precise)
                    self.assertEqual(state, 'conflict')
                    self.assertTrue(review_issue(pending))
                    self.assertEqual(_merge(dict(first, verdict='incorrect'), second, q)[1], 'conflict')
                third = vote(a, 'incorrect')
                self.assertTrue(review_issue(reconcile_tie(pending, first, second, third, q)[0]))
        for a, b in [('−５', '-5'), ('２０％', '20%'), ('２²', '2²')]:
            self.assertEqual(_merge(vote(a, 'correct'), vote(b, 'correct'), question())[1], 'agreed')
        self.assertEqual(_merge(vote('a', 'correct'), vote('A', 'correct'),
                                question(type='选择题', answer='A'))[1], 'agreed')

    def test_按题重批保留教师转录和教师已改判分(self):
        q = question(region_version=1)
        for manual in (False, True):
            before = vote('2²', 'correct' if manual else 'needs_review', teacher_transcription=True,
                          teacher_verdict=manual, transcription_region_version=1,
                          verdict_region_version=1, region_stale=True, answer_stale=True)
            old = dict(results=[before], coordinate_space='template')
            new = dict(results=[vote('22', 'incorrect')], coordinate_space='template', auto_review_summary={})
            merged = regrade.merge_results(old, new, {'a'}, [q], PAPER, preserve_teacher=True)
            row, = merged['results']
            self.assertEqual(row['transcription'], '2²')
            self.assertEqual(row['verdict'], 'correct' if manual else 'needs_review')
            self.assertFalse(row.get('auto_approved'))

    def test_重开不把单位冲突改成同一选项(self):
        q = dict(Q, type='单位选择填空', answer='m', rubric='单位符号区分大小写。')
        item = dict(state='conflict', first=vote('m', 'correct'), second=vote('M', 'incorrect'))
        row = vote('m', 'needs_review')
        run = dict(revision=1, results=[row], dual_review=dict(items={'a': item}))
        project = dict(subject_pack=MATH, questions=[q], revision=1, runs=[run])
        repair_saved_review(project)
        self.assertEqual(row['verdict'], 'needs_review')
        self.assertNotIn('_grading_preset', q)

    def test_判分不能补写学生未写的步骤(self):
        q = question(type='应用题', rubric='必须写计算式和答句，只写结果不得分。', answer='50元',
                     prompt='每包10元，5包多少钱？')
        fake = dict(id='a', transcription='10×5=50元', verdict='correct', reason='已列式',
                    answer_bbox=RIGHT, teacher_verdict=True, auto_approved=True, score_ratio=1)
        run, _ = run_paper([q], [[read('50元')], [fake]])
        row, = run['results']
        self.assertTrue(review_issue(row))
        self.assertEqual(row['transcription'], '50元')
        self.assertNotIn('teacher_verdict', row)
        self.assertNotIn('score_ratio', row)
        self.assertNotEqual(row['answer_bbox'], RIGHT)
        reason = '只写结果，未列式，也没有答句。'
        answer = vote('50元', 'correct', reason)
        for rule, expected in [(q['rubric'], 'needs_review'), ('只要求结果。', 'correct')]:
            task = dict(q, rubric=rule)
            self.assertEqual(engine.apply_rubric(task, answer, answer)['verdict'], expected)
            self.assertEqual(_prediction(json.dumps(answer), task)['verdict'], expected)
        self.assertFalse(adjudicate(vote('50元', 'needs_review'), q,
                         dict(answer='50元', blank=False, confidence='high', verdict='correct', reason=reason), PAPER))

    def test_算式中的分数与半分证据分开(self):
        weighted = '满分4分，列式3分，单位1分。得2分判半对。'
        even = '满分4分，列式、计算各2分。列式正确计算错误给半对。'
        four = '满分4分，列式、计算、单位、答句各1分。恰得2分判半对。'
        for rule, reason, expected in [
            (weighted, '列式正确，未写单位，通分后，得1/2。', 'needs_review'),
            (weighted, '通分后学生得1/2。', 'needs_review'),
            (weighted, '列式正确，未写单位，实得3分。', 'needs_review'),
            (weighted, '得分率为1/2。', 'partial'),
            (even, '列式正确，学生得3/4，正确结果为1/2。', 'partial'),
            (even, '计算错误，学生得3/4分。', 'needs_review'),
            (even, '计算错误，学生得3/4。', 'needs_review'),
            (four, '满分4分，只有单位错误，扣1分。', 'needs_review'),
            (four, '漏写单位，扣1分。', 'needs_review'),
            (four, '漏写单位，扣1分。没有答句，扣1分。实得2分。', 'partial'),
            (four, '满分4分，共扣2分。', 'partial'),
            ('列式正确但未写单位给半对。', '只缺单位。', 'partial'),
            ('未写单位不得给半对。', '只缺单位。', 'needs_review'),
            ('未写单位给半对。上述规定已撤销。', '只缺单位。', 'needs_review'),
        ]:
            q = question(type='应用题', rubric=rule, answer='1/2米')
            answer = vote('1/3+1/6=1/2', 'partial', reason, score_ratio=.5)
            with self.subTest(rule=rule, reason=reason):
                checked = engine.apply_rubric(q, answer, answer)
                self.assertEqual(checked['verdict'], expected)
                self.assertEqual(_prediction(json.dumps(answer), q)['verdict'], expected)
                if expected == 'needs_review':
                    self.assertNotIn('score_ratio', checked)
                    self.assertTrue(review_issue(_merge(answer, answer, q)[0]))
                    self.assertTrue(review_issue(reconcile_tie(checked, answer, answer, answer, q)[0]))

    def test_应用题确认部分分细则不等于授权一半(self):
        from core.answers import confirm_rubric
        rule = '列式正确得部分分，结果正确得满分。算式：12×5=60（个）。'
        task = dict(Q, type='应用题', prompt='每袋12个，5袋有多少个？', answer='60个',
                    rubric=rule, confirmed=False)
        confirm_rubric(task, individual=True)
        pack = next(p for p in subjects.SUBJECT_PRESETS if subjects.title(p) == '数学 v1.2')
        q, = math_questions({'subject_pack': pack}, [task])
        reason = '学生列式正确但末步算错，按列式正确得部分分判为partial。'
        old = vote('12×5=55', 'partial', reason, score_ratio=.5)
        for precise in (False, True):
            run, _ = run_paper([q], [[read(old['transcription'])],
                                     [dict(id='a', verdict='partial', reason=reason, score_ratio=.5)]],
                               precise=precise)
            row, = run['results']
            self.assertTrue(review_issue(row))
            self.assertTrue(row['partial_score_hold'])
            self.assertNotIn('score_ratio', row)
            self.assertIn('一半', row['reason'])
        self.assertEqual(_prediction(json.dumps(old), q)['verdict'], 'needs_review')
        self.assertEqual(_merge(old, old, q, precise=True)[1], 'uncertain')
        current = vote(old['transcription'], 'needs_review')
        self.assertEqual(reconcile_tie(current, old, old, old, q)[1], 'uncertain')
        self.assertFalse(adjudicate(current.copy(), q, dict(old, confidence='high', blank=False,
                                                            answer=old['transcription']), PAPER))
        teacher = dict(old, teacher_verdict=True, reviewed=True)
        self.assertEqual(merge_auto_review([teacher], [old], [q], {'a': 'line'})[0], [teacher])
        for control in (task, dict(q, _grading_preset='数学 v1.1'), dict(q, _grading_preset='历史 v1.2'),
                        dict(q, type='计算填空题')):
            self.assertEqual(engine.apply_rubric(control, old, old), old)

    def test_应用题只从本题细则核实部分分比例(self):
        q = question(type='解决问题', _grading_preset='数学 v1.2', answer='60个')
        vague = '列式正确得部分分，结果正确得满分。'
        for rule, note in [
            (vague, '列式正确，计算有误。'), (vague, '模型判半对，得分率50%。'),
            (vague, '满分4分，实得2分。'), ('满分4分。' + vague, '列式正确。'),
            ('列式正确得过程分。', '给半对。'), ('三问等权，答对一问给部分分。', '只对一问。'),
            ('列式正确得部分分。算式：1÷2=50%。', '算得1/2。'),
            (vague + '甲、乙各占50%。用时半分钟，走了0.5分米。', '只对列式。'),
            ('列式、计算与结果等权。' + vague, '只对列式。'),
            ('两问权重为1:2。' + vague, '模型估计得分率50%。'),
            ('满分4分，列式正确得部分分（1分）。', '列式正确。'),
            ('满分4分，列式正确得部分分（0.5分）。', '列式正确。'),
            ('满分4分，列式正确得0.5分。', '列式正确。'),
            ('满分4分，列式2分，计算1分，答句1分。' + vague, '只对列式。'),
            ('列式正确得部分分，结果错误不得给半对。', '列式正确。'),
        ]:
            for extra in ({}, {'score_ratio': .5}):
                row = vote('12×5=55', 'partial', note, **extra)
                with self.subTest(rule=rule, note=note, extra=extra):
                    result = engine.apply_rubric(dict(q, rubric=rule), row, row)
                    self.assertEqual(result['verdict'], 'needs_review')
                    self.assertNotIn('score_ratio', result)
        row = vote('12×5=55', 'partial', '只对列式。', score_ratio=.5)
        for rule in ('列式正确计算错误给半对。', '列式正确得半分。', '列式正确得0.5分。',
                     '两问等权，答对一问给部分分。', '列式与结果各占50%。' + vague,
                     '列式与计算两项各2分。' + vague, '两问权重为1:1，答对一问给部分分。',
                     '列式正确得部分分，过程分占满分的二分之一。',
                     '满分4分，列式正确得部分分（2分）。', '满分4分，列式2分，计算2分。' + vague,
                     '列式正确得部分分，部分分按半对计。'):
            with self.subTest(rule=rule):
                self.assertEqual(engine.apply_rubric(dict(q, rubric=rule), row, row), row)
        weighted = dict(q, rubric='满分4分，列式2分，计算1分，答句1分。' + vague)
        earned = dict(row, reason='只对列式，本题实得2分。')
        self.assertEqual(engine.apply_rubric(weighted, earned, earned), earned)

    def test_相邻填空只拦截落入另一格的读数(self):
        q = question()
        right = question(id='b', label='2', prompt='计算 1+3。', bbox=RIGHT, write_box=RIGHT)
        seen = [.332, .29, .35, .313]
        self.assertTrue(math_neighbor_owns(seen, q, [q, right]))
        for other in [dict(right, layout_confirmed=False), dict(right, page=2),
                      dict(right, write_box=[.30, .28, .47, .34]), dict(right, type='应用题')]:
            self.assertFalse(math_neighbor_owns(seen, q, [q, other]))
        self.assertFalse(math_neighbor_owns(seen, Q, [Q, right]))
        self.assertFalse(math_neighbor_owns([.302, .29, .35, .313], q, [q, right]))
        for student in (True, False):
            for precise in (True, False):
                for duplicate in (True, False):
                    first = read('4', answer_bbox=[.908, .39, .99, .54] if duplicate else [.36, .39, .44, .54])
                    second = read('4', id='b', answer_bbox=[.18, .39, .265, .54])
                    scores = [dict(id=k, verdict='correct', reason='结果正确') for k in ('a', 'b')]
                    with self.subTest(student=student, precise=precise, duplicate=duplicate):
                        run, _ = run_paper([q, right], [[first, second], scores] * 2,
                                           digits=('4',) if duplicate else ('4', '4'),
                                           precise=precise, student=student)
                        a, b = run['results']
                        self.assertEqual(review_issue(a), duplicate)
                        self.assertEqual(a['verdict'], 'needs_review' if duplicate else 'correct')
                        self.assertEqual(b['verdict'], 'correct')
                        self.assertFalse(review_issue(b))
