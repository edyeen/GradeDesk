"""在内存中合成同版印刷卡，覆盖本地判空、疑点保留和题号批注。"""
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core.auto_review import grade_with_review
from core.geometry import encode
from core.layout import output_issue, review_issue
from core.marks import review_symbol
from core.omr import rect
from core.reference_pair import STUDENT_REFERENCE, physical_scan


PAPER = [210, 297]
XS = (200, 255, 310, 365)
CELLS = [[x/700, 400/990, (x+40)/700, 430/990] for x in XS]
NUMBER = [150/700, 400/990, 176/700, 430/990]


def printed_card(letters=True):
    gray = np.full((990, 700), 255, np.uint8)
    cv2.putText(gray, '17', (150, 421), cv2.FONT_HERSHEY_SIMPLEX, .6, 0, 1)
    for x, letter in zip(XS, 'ABCD'):
        cv2.rectangle(gray, (x, 400), (x+39, 429), 0, 1)
        if letters:
            cv2.putText(gray, letter, (x+14, 421), cv2.FONT_HERSHEY_SIMPLEX, .6, 0, 1)
    return gray


def page(gray):
    return dict(encode(cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)), pdf_mm=PAPER)


class VerifiedOmrBlankTests(unittest.TestCase):
    def setUp(self):
        self.scan = printed_card()
        self.blank = physical_scan(page(self.scan), PAPER)
        self.question = dict(id='q17', label='17', page=1, type='涂卡单选', answer='B',
                             confirmed=True, layout_source='manual', layout_confirmed=True,
                             omr_boxes=CELLS, write_box=rect(CELLS), number_bbox=NUMBER)
        network = patch('core.engine._call_model_network', side_effect=AssertionError('禁止联网'))
        self.network = network.start()
        self.addCleanup(network.stop)
        self.addCleanup(self.network.assert_not_called)

    def grade(self, template=None, **registration):
        reg = dict(accepted=True, alignment_checked=True, mode='printed_tiles', heldout_p95_px=.3)
        reg.update(registration)
        run = grade_with_review(
            {'_grading_mode': 'precise'}, [self.question], [template or self.blank],
            {'mapping': [1]}, PAPER, lambda _: None, prepared={1: (page(self.scan), reg)})
        return run['results'][0]

    def assert_pending(self, row):
        self.assertEqual(row['verdict'], 'needs_review')
        self.assertTrue(row['uncertain'] and review_issue(row))
        self.assertFalse(row['is_blank'] or row.get('omr_blank_verified') or row['reviewed'])
        self.assertNotIn('score_ratio', row)
        self.assertIsNone(review_symbol(row, self.question, {}, PAPER))

    def test_同版有印刷字母的实扫空题给零分并只圈题号(self):
        row = self.grade()
        self.assertTrue(row['omr_blank_verified'] and row['is_blank'] and row['reviewed'])
        self.assertEqual((row['verdict'], row['score_ratio'], row['ink_state']), ('incorrect', 0., 'no_ink'))
        self.assertFalse(row['uncertain'] or review_issue(row) or output_issue(row))
        self.assertIsNone(row['answer_bbox'])
        symbol = review_symbol(row, self.question, {}, PAPER)
        self.assertTrue(symbol['circle'])
        x, y, u, v = symbol['box']
        a, b, c, d = NUMBER
        np.testing.assert_allclose([x+u, y+v], [a+c, b+d])
        self.assertAlmostEqual(((c-a)/(u-x))**2 + ((d-b)/(v-y))**2, 1.)
        self.assertLess(u, CELLS[0][0])

    def test_浅笔迹和选项外旁写均需核对(self):
        for label, x, y in [('格内', 263, 409), ('格间', 246, 409),
                            ('右侧', 413, 409), ('上方', 263, 383), ('下方', 263, 435)]:
            with self.subTest(label=label):
                self.scan = printed_card()
                # 细且浅，墨量不足以认作填涂，但与空白卡有连续的笔迹差异。
                cv2.line(self.scan, (x, y), (x, y+10), 231, 1)
                self.assert_pending(self.grade())

    def test_字母旁写在题号与选项之间或末格以外(self):
        for x in (178, 412):
            with self.subTest(x=x):
                self.scan = printed_card()
                cv2.putText(self.scan, 'B', (x, 422), cv2.FONT_HERSHEY_SIMPLEX, .6, 0, 2)
                self.assert_pending(self.grade())

    def test_单选双涂不判空且正常填涂仍可得分(self):
        self.scan[402:428, 257:293] = 0
        row = self.grade()
        self.assertEqual((row['transcription'], row['verdict'], row['is_blank']), ('B', 'correct', False))
        self.scan[402:428, 312:348] = 0
        self.assert_pending(self.grade())

    def test_空框无印刷字母或印刷缺损不能证明未涂(self):
        self.scan = printed_card(letters=False)
        self.assert_pending(self.grade(physical_scan(page(self.scan), PAPER)))
        self.assert_pending(self.grade())

    def test_仅物理空白卡可作判空依据(self):
        for fields in (dict(paper_reference=None), dict(student_card_template=True),
                       dict(student_consensus=True), dict(answer_mode='teacher'),
                       dict(teacher_layout='colour', clean_reference=self.blank),
                       dict(reference_kind=STUDENT_REFERENCE)):
            with self.subTest(fields=list(fields)):
                self.assert_pending(self.grade(dict(self.blank, **fields)))

    def test_题号缺失或与本题不匹配不能判空(self):
        for box in (None, CELLS[0], [.21, .6, .25, .63]):
            with self.subTest(box=box):
                self.question['number_bbox'] = box
                self.assert_pending(self.grade())

    def test_对齐未核验或有打印变换拒绝评分(self):
        for reg in (dict(alignment_checked=False), dict(print_frame={'source_size': [700, 990]})):
            with self.subTest(reg=reg), self.assertRaisesRegex(ValueError, '重新核对'):
                self.grade(**reg)

    def test_配准拒绝或有纸型警告不能证明未涂(self):
        for reg in (dict(accepted=False), dict(alignment_failed=True), dict(paper_frame_warning='纸型不一致')):
            with self.subTest(reg=reg):
                self.assert_pending(self.grade(**reg))

    def test_题号擦掉或远处旁写或配准误差大时仍复核(self):
        for reg in ({'mode':'ai_local'},{'accepted':None},{'heldout_p95_px':11}):
            self.assert_pending(self.grade(**reg))
        self.scan[400:430,150:176]=255
        self.assert_pending(self.grade())
        self.scan=printed_card()
        cv2.putText(self.scan,'B',(429,421),0,.6,0,1)
        self.assert_pending(self.grade())

    def test_多选空题仍由教师核对(self):
        self.question.update(type='涂卡多选', answer='AB')
        self.assert_pending(self.grade())
