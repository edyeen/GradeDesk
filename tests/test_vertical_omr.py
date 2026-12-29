"""旧版手工竖排题框的同版差分。只用内存合成的印刷卡。"""
from copy import deepcopy
from threading import Event
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core.card_layout import grid_bubbles_from_rect
from core.demo_answers import read_demo
from core.omr import grade, rect
from core.omr_pair import card_templates, compare
from test_card_corner_registration import card, H, W
from test_omr_pair import page


X, Y, WIDTH, STEP = 370, 150, 34, 28
NUMBER = [(X-40)/W, (Y+2)/H, (X-14)/W, (Y+25)/H]


def manual():
    # omr_ui.generate 的竖排分格方式。新建时不生成题号框，也不另存方向。
    drag = [X/W, Y/H, (X+WIDTH)/W, (Y+4*STEP)/H]
    cells, = grid_bubbles_from_rect(drag, 1, 1, 4, orientation='vertical')
    return dict(id='P1:P1-Q7', page=1, label='7', type='涂卡单选', answer='', rubric='',
                confirmed=False, needs_context=True, layout_confirmed=True, layout_source='manual',
                omr_boxes=cells, option_letters=list('ABCD'), bbox=rect(cells), write_box=rect(cells))


def sheet(filled='', number='7'):
    image = card()
    cv2.putText(image, number, (X-36, Y+20), 0, .65, (0, 0, 0), 2)
    for i, letter in enumerate('ABCD'):
        y = Y + STEP*i
        cv2.rectangle(image, (X+2, y+2), (X+WIDTH-3, y+STEP-3), (25, 25, 25), 1)
        cv2.putText(image, letter, (X+11, y+20), 0, .55, (25, 25, 25), 1)
        if letter in filled:
            image[y+3:y+STEP-3, X+3:X+WIDTH-3] = 8
    return image


def gray(filled='', number='7'):
    return sheet(filled, number)[:, :, 0].copy()


class VerticalPairTests(unittest.TestCase):
    def setUp(self):
        self.ref = gray()
        self.q = dict(manual(), answer='C', confirmed=True, needs_context=False, number_bbox=NUMBER)

    def student(self, scan, **extra):
        q = dict(self.q, **extra)
        return grade(q, scan, dict(alignment_checked=True, accepted=True), [195, 270],
                     baseline=self.ref, questions=[q], physical_blank=True)

    def test_旧版手工题无题号框示范卡与学生卡各自偏移(self):
        q = manual()
        before = deepcopy(q)
        templates = card_templates(dict(card_mode=True, questions=[q], blank=[page(sheet())]))
        demo = page(sheet('C'), 8, -6, answer_key=True, teacher_demo=True)
        with patch('core.engine.call_model', side_effect=AssertionError('不可请求模型')):
            result = read_demo({}, [q], [demo], None, lambda *_: None, Event(), templates=templates)
        item, = result['questions']
        self.assertEqual(q, before)
        self.assertEqual((item['answer'], item['demo_answer_source'], item['confirmed']), ('C', 'blank_diff', False))
        self.assertEqual(item['omr_boxes'], before['omr_boxes'])
        item.update(confirmed=True)
        row = self.student(np.roll(gray('C'), (4, -3), axis=(0, 1)), number_bbox=None, **item)
        self.assertEqual((row['transcription'], row['verdict'], row['omr_source']), ('C', 'correct', 'blank_diff'))
        self.assertTrue(row['reviewed'])
        self.assertEqual(row['answer_bbox'], before['omr_boxes'][2])

    def test_空白和多涂示范卡不能回填(self):
        q = manual()
        templates = [page(sheet(), blank_card_template=True)]
        for filled in ('', 'AC'):
            demo = page(sheet(filled), -3, 6, answer_key=True, teacher_demo=True)
            with self.subTest(filled=filled), self.assertRaisesRegex(ValueError, '未读到明确填涂'):
                read_demo({}, [q], [demo], None, lambda *_: None, Event(), templates=templates)
            self.assertFalse(q['answer'] or q['confirmed'])

    def test_原顺序和题号随局部配准核实(self):
        for i, letter in enumerate('ABCD'):
            with self.subTest(letter=letter):
                row = self.student(np.roll(gray(letter), (-3, 4), axis=(0, 1)))
                self.assertEqual(row['transcription'], letter)
                self.assertEqual(np.argmax(row['omr_levels']), i)
                self.assertEqual(row['answer_bbox'], self.q['omr_boxes'][i])
        self.assertEqual(self.student(gray('B', '2'))['verdict'], 'needs_review')
        self.assertEqual(self.student(gray('BD'))['verdict'], 'needs_review')
        self.assertEqual(compare(self.q, gray('BD'), self.ref, multi=True).text, 'BD')

    def test_空选只圈已核实的题号(self):
        row = self.student(np.roll(self.ref, (2, -4), axis=(0, 1)))
        self.assertTrue(row.get('omr_blank_verified'), row)
        self.assertFalse(row['position_pending'])
        self.assertLess(row['mark_box'][2], self.q['write_box'][0])
        self.assertAlmostEqual(row['mark_box'][1]+row['mark_box'][3], NUMBER[1]+NUMBER[3])
        for box in (None, self.q['omr_boxes'][0]):
            self.assertEqual(self.student(self.ref, number_bbox=box)['verdict'], 'needs_review')
        self.assertEqual(self.student(gray(number='3'))['verdict'], 'needs_review')

    def test_相邻题号与错序字母不能作证(self):
        # 上一道题的印刷号虽与底图一致，也不属于本题。
        cv2.putText(self.ref, '6', (X-36, Y-6), 0, .65, 0, 2)
        other = [(X-40)/W, (Y-24)/H, (X-14)/W, (Y-2)/H]
        combined = [*other[:3], (Y+4*STEP)/H]
        for box in (other, combined):
            self.assertEqual(self.student(self.ref, number_bbox=box)['verdict'], 'needs_review')
        self.assertEqual(self.student(gray('D'), option_letters=list('ABDC'))['verdict'], 'needs_review')

    def test_竖排边缘小点和第二处作答分开(self):
        scan = gray('A')
        y = Y+STEP
        scan[y+4:y+9, X+8:X+13] = 36
        self.assertEqual(compare(self.q, scan, self.ref).text, 'A')
        for selected in ('', 'A'):
            for kind in ('浅涂', '竖划', '横划', '格间笔迹'):
                with self.subTest(selected=selected, kind=kind):
                    scan = gray(selected)
                    if kind == '浅涂':
                        area = scan[y+4:y+24, X+5:X+28]
                        np.minimum(area, 193, out=area)
                    elif kind == '竖划':
                        cv2.line(scan, (X+11, y+4), (X+11, y+23), 65, 2)
                    elif kind == '横划':
                        cv2.line(scan, (X+6, y+12), (X+28, y+12), 80, 2)
                    else:
                        cv2.line(scan, (X+6, y+STEP), (X+28, y+STEP), 35, 1)
                    self.assertEqual(self.student(scan)['verdict'], 'needs_review')

    def test_沿列和横跨单格的阴影不算填涂(self):
        for start, stop, pad in ((Y, Y+4*STEP, 10), (Y+STEP, Y+2*STEP, 10), (Y-10, Y+4*STEP+10, -4)):
            scan = self.ref.copy()
            scan[start:stop, X-pad:X+WIDTH+pad] //= 4
            for multi in (False, True):
                reading = compare(self.q, scan, self.ref, multi=multi)
                self.assertFalse(reading.text or reading.empty, reading)
        self.assertEqual(compare(self.q, gray('ABCD'), self.ref, multi=True).text, 'ABCD')

    def test_错序重叠歪斜不能重排后给答案(self):
        for kind in ('倒序', '中间交换', '重叠', '逐格偏斜'):
            cells = deepcopy(self.q['omr_boxes'])
            if kind == '倒序':
                cells.reverse()
            elif kind == '中间交换':
                cells[1], cells[2] = cells[2], cells[1]
            elif kind == '重叠':
                cells[1][1] -= 2/H
            else:
                for i, b in enumerate(cells):
                    b[0] += i*4/W
                    b[2] += i*4/W
            with self.subTest(kind=kind):
                q = dict(self.q, omr_boxes=cells, write_box=rect(cells))
                for scan in (gray('A'), self.ref):
                    self.assertFalse(compare(q, scan, self.ref).levels)
